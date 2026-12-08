"""Rules the gateway runs itself: the Sieve subset, checked and evaluated."""

from __future__ import annotations

import time

import pytest

from mail_mcp.rules import (
    Decision,
    Filing,
    Message,
    RuleError,
    compile_rules,
    evaluate,
    summary,
)

NEWSLETTER = (
    b"From: \"Le Journal\" <news@journal.example>\r\n"
    b"To: francois@example.test\r\n"
    b"Subject: =?utf-8?q?R=C3=A9sum=C3=A9_du_jour?=\r\n"
    b"List-Id: Le Journal <daily.journal.example>\r\n"
    b"X-Spam-Flag: NO\r\n"
    b"\r\n"
)
PERSONAL = (
    b"From: Alice Martin <alice@Friends.example>\r\n"
    b"To: francois@example.test, other@example.test\r\n"
    b"Cc: \"Bob\" <bob@work.example>\r\n"
    b"Subject: Dinner\r\n"
    b"\r\n"
)


def decide(script: str, header: bytes = NEWSLETTER, size: int = 1000, folders=None) -> Decision:
    return evaluate(compile_rules(script), Message(header, size), folders)


# ---------------------------------------------------------------------------
# What a script decides
# ---------------------------------------------------------------------------


def test_no_rule_keeps_the_message_as_it_is():
    decision = decide("")
    assert decision == Decision(keep=True)
    assert not decision.acts
    assert decision.describe() == "left in the inbox"


def test_fileinto_moves_and_cancels_the_implicit_keep():
    decision = decide(
        'require "fileinto";\n'
        'if header :contains "list-id" "journal.example" { fileinto "Newsletters"; }'
    )
    assert decision == Decision(keep=False, filings=(Filing("Newsletters"),))
    assert decision.describe() == "moved to Newsletters"


def test_fileinto_copy_keeps_the_message_in_the_inbox():
    decision = decide('require ["fileinto", "copy"]; fileinto :copy "Archive";')
    assert decision.keep
    assert decision.filings == (Filing("Archive", copy=True),)
    assert decision.describe() == "copied to Archive; kept in the inbox"


def test_flags_follow_the_variable_and_the_flags_tag():
    decision = decide(
        'require ["fileinto", "imap4flags"];\n'
        'addflag "\\\\Seen";\n'
        'fileinto "Newsletters";\n'
        'fileinto :copy :flags "\\\\Flagged $Important" "Kept";\n'
    )
    assert not decision.keep
    assert decision.filings == (
        Filing("Newsletters", ("\\Seen",)),
        Filing("Kept", ("\\Flagged", "$Important"), copy=True),
    )
    # The last folder is where the message goes; the others get a copy.
    assert decision.describe() == (
        "copied to Newsletters (marked read); moved to Kept (flagged, tagged $Important)"
    )


def test_implicit_keep_carries_the_flags():
    decision = decide('require "imap4flags"; setflag "\\\\flagged"; addflag "work";')
    assert decision == Decision(keep=True, keep_flags=("\\Flagged", "work"))
    assert decision.describe() == "kept in the inbox (flagged, tagged work)"


def test_removeflag_takes_flags_off_the_variable():
    decision = decide(
        'require "imap4flags"; addflag ["a", "B", "\\\\Seen"]; removeflag "b"; keep;'
    )
    assert decision.keep_flags == ("a", "\\Seen")


def test_stop_ends_the_script():
    decision = decide('require "fileinto"; fileinto "First"; stop; fileinto "Second";')
    assert decision.filings == (Filing("First"),)


def test_elsif_and_else_take_the_first_branch_that_holds():
    script = (
        'require "fileinto";\n'
        'if address :is "from" "nobody@example.test" { fileinto "A"; }\n'
        'elsif address :domain :is "from" "journal.example" { fileinto "B"; }\n'
        'else { fileinto "C"; }\n'
    )
    assert decide(script).filings == (Filing("B"),)
    assert decide(script, PERSONAL).filings == (Filing("C"),)


def test_fileinto_inbox_is_a_keep():
    decision = decide('require ["fileinto", "imap4flags"]; fileinto :flags "\\\\Seen" "INBOX";')
    assert decision == Decision(keep=True, keep_flags=("\\Seen",))


def test_the_same_folder_twice_is_one_copy():
    decision = decide(
        'require ["fileinto", "copy"]; fileinto :copy "A"; fileinto "B"; fileinto "A";'
    )
    assert [filing.folder for filing in decision.filings] == ["A", "B"]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "test, holds",
    [
        ('header :contains "subject" "RÉSUMÉ"', False),  # ASCII case folding only
        ('header :contains "subject" "résumé"', True),  # encoded words decoded
        ('header :comparator "i;unicode-casemap" :contains "subject" "RÉSUMÉ"', True),
        ('header :comparator "i;octet" :contains "subject" "résumé"', False),
        ('header :is "x-spam-flag" "no"', True),
        ('header :is "x-spam-flag" ["yes", "maybe"]', False),
        ('header :matches "list-id" "*<*.journal.example>"', True),
        ('header :matches "list-id" "le journal ?daily*"', True),
        ('header :matches "subject" "\\\\*"', False),
        ('address :is "from" "NEWS@journal.example"', True),
        ('address :localpart :is "from" "news"', True),
        ('address :domain :is "to" "example.test"', True),
        ('address :all :contains ["to", "cc"] "nobody"', False),
        ('exists ["list-id", "from"]', True),
        ('exists ["list-id", "x-missing"]', False),
        ('size :over 999', True),
        ('size :over 1K', False),
        ('size :under 1K', True),
        ('not size :under 1K', False),
        ('allof (true, header :contains "from" "journal")', True),
        ('anyof (false, exists "x-missing")', False),
        ('true', True),
        ('false', False),
    ],
)
def test_tests(test, holds):
    decision = decide(f'require "fileinto";\nif {test} {{ fileinto "Hit"; }}')
    assert (decision.filings == (Filing("Hit"),)) is holds


def test_address_reads_every_address_of_every_field():
    script = 'require "fileinto"; if address :domain :is "cc" "work.example" { fileinto "W"; }'
    assert decide(script, PERSONAL).filings == (Filing("W"),)


def test_mailboxexists_checks_the_folders():
    script = (
        'require ["fileinto", "mailbox"];\n'
        'if mailboxexists "Lists" { fileinto "Lists"; } else { fileinto "Other"; }'
    )
    assert decide(script, folders={"Lists"}).filings == (Filing("Lists"),)
    assert decide(script, folders={"Archive"}).filings == (Filing("Other"),)


def test_matches_with_stars_stays_fast():
    value = b"Subject: " + b"a" * 5000 + b"\r\n\r\n"
    script = 'require "fileinto"; if header :matches "subject" "*a*a*a*a*a*b" { fileinto "X"; }'
    start = time.monotonic()
    assert decide(script, value).filings == ()
    assert time.monotonic() - start < 2


def test_summary_names_sender_and_subject():
    assert summary(Message(NEWSLETTER)) == {
        "from": "news@journal.example",
        "subject": "Résumé du jour",
    }


def test_multiline_strings():
    script = 'require "fileinto";\nif header :is "subject" text:\nDinner\n.\n { fileinto "X"; }'
    # The text: string ends with a line break, so it does not equal "Dinner".
    assert decide(script, PERSONAL).filings == ()
    script = 'require "fileinto";\nif header :matches "subject" text:\nDin*\n.\n { fileinto "X"; }'
    assert decide(script, PERSONAL).filings == ()


# ---------------------------------------------------------------------------
# What is refused, and how it is said
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "script, words",
    [
        ('redirect "someone@evil.test";', "forwards mail"),
        ('require "vacation"; vacation "Away";', "automatic replies"),
        ('reject "No";', "bounces mail"),
        ("discard;", 'fileinto "Trash"'),
        ('require "imap4flags"; addflag "\\\\Deleted";', 'fileinto "Trash"'),
        ('require "envelope";', "no envelope"),
        ('require "body";', "only the headers"),
        ('if envelope :is "from" "a@b.c" { keep; }', "no envelope"),
        ('if header :regex "subject" "a+" { keep; }', "regular expressions"),
        ('if address :user "to" "x" { keep; }', ":user and :detail"),
        ('require "nonsense";', "does not know the extension"),
        ("frobnicate;", "unknown command"),
        ('if blah "x" { keep; }', "unknown test"),
        ('if header :contains "subject" { keep; }', "takes the header names, then"),
        ("keep", "the script ends too early"),
        ("if true { keep;", "the script ends too early"),
        ("keep; }", "without a matching {"),
        ('fileinto "A" "B";', "one folder name"),
        ("else { keep; }", "must follow if"),
        ('if header :comparator "i;nope" :is "a" "b" { keep; }', "not supported"),
        ('if true { require "fileinto"; }', "top of the script"),
        ('if header :is "subject" "unclosed { keep; }', "not closed"),
        ('require "imap4flags"; addflag "my flag)";', "cannot be an IMAP flag"),
        ('require "imap4flags"; addflag "\\\\Bogus";', "is not an IMAP flag"),
        ('if size :over "big" { keep; }', "size takes :over or :under"),
    ],
)
def test_refusals_say_why(script, words):
    with pytest.raises(RuleError) as caught:
        compile_rules(script)
    assert words in str(caught.value)


def test_errors_name_the_line():
    with pytest.raises(RuleError) as caught:
        compile_rules('require "fileinto";\n\nif true {\n  frobnicate;\n}\n')
    assert caught.value.line == 4
    assert str(caught.value).startswith("Line 4: ")


def test_comments_are_ignored():
    script = (
        "# sort the newsletters\n"
        'require "fileinto"; /* block\ncomment */\n'
        'if header :contains "list-id" "journal" { fileinto "N"; } # done\n'
    )
    assert decide(script).filings == (Filing("N"),)


def test_empty_rules_are_empty():
    assert compile_rules("").empty
    assert compile_rules('require "fileinto";\n# nothing yet\n').empty
    assert not compile_rules("keep;").empty
