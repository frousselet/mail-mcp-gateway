"""The stylesheet and the script, served as real assets rather than inlined.

Keeping them out of the HTML buys three things: the pages carry no inline
``style`` or ``on*`` attribute, so a strict Content-Security-Policy can forbid
both; the browser caches them; and the design tokens live in one place instead
of being sprinkled through f-strings.

No build step, no dependency: these are Python strings served by Python routes,
plus the two typefaces, which ship as files beside this module (``fonts/``, SIL
Open Font License). Every version is the hash of the content, so a changed asset
busts the cache by itself.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

APP_CSS = """
/* The look borrows from the post: the gateway stands between an agent and
   your mail the way a sorting office stands between a sender and a letter.
   Each device carries information rather than decoration:
   - the security-envelope pattern marks the private side: the band under the
     masthead once signed in, the whole page outside it;
   - the postmark on the dashboard stamps the verdict and the time it was made;
   - figures and connection details sit in joined boxes, like a postal form;
   - outcomes are rubber stamps: an outline, a word, never colour alone.
   Atkinson Hyperlegible is set throughout because the pages are full of
   identifiers people copy by eye (client IDs, hosts, addresses), and it was
   drawn to keep 0/O, 1/l/I and similar pairs apart. */

/* ---------------------------------------------------------------- tokens */
:root {
  color-scheme: light dark;
  --font: "Atkinson Hyperlegible Next", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --mono: "Atkinson Hyperlegible Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;

  /* The classical scale: 12 14 16 18 21 24 36 48. */
  --t-xs: .75rem; --t-sm: .875rem; --t-base: 1rem; --t-md: 1.125rem;
  --t-lg: 1.3125rem; --t-xl: 1.5rem; --t-2xl: 2.25rem; --t-3xl: 3rem;
  --lh: 1.5; --lh-tight: 1.15;

  --s1: .25rem; --s2: .5rem; --s3: .75rem; --s4: 1rem;
  --s5: 1.5rem; --s6: 2rem; --s7: 3rem; --s8: 4rem;

  /* Radii follow the object: paper is nearly square, a stamp is cut, a
     control is soft enough to read as something to press. */
  --r-sheet: 6px; --r-stamp: 3px; --r-field: 6px; --r-button: 8px;

  --paper: #eef1f5; --sheet: #ffffff; --sheet-2: #f5f7fa;
  --ink: #1b2547; --ink-2: #535e7a;
  --rule: #d3d9e3; --rule-strong: #7d87a0;
  --stamp: #4a3aa7; --stamp-hover: #392b8c; --stamp-ink: #ffffff; --stamp-wash: #4a3aa714;
  --frank: #b42a22; --frank-hover: #8f1f19; --frank-wash: #b42a2214;
  --ok: #176a3c; --ok-wash: #176a3c14;
  --warn: #8a5300; --warn-wash: #8a530017;
  --focus: #4a3aa7;
  /* Chart marks, run through the palette validator against #ffffff: both in
     the lightness band, CVD separation 23.4 (protan), over 3:1. */
  --chart-1: #4a3aa7; --chart-alert: #d23a2a;

  --guilloche: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='10'%3E%3Cg fill='none' stroke='%23cdd5e2' stroke-width='1'%3E%3Cpath d='M0 5c5-5 15-5 20 0s15 5 20 0'/%3E%3Cpath d='M0 5c5 5 15 5 20 0s15-5 20 0'/%3E%3C/g%3E%3C/svg%3E");
  --waves-ok: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='32' height='30'%3E%3Cg fill='none' stroke='%234a3aa7' stroke-width='2.2'%3E%3Cpath d='M-16 4q8-4 16 0t16 0t16 0t16 0M-16 11.3q8-4 16 0t16 0t16 0t16 0M-16 18.6q8-4 16 0t16 0t16 0t16 0M-16 26q8-4 16 0t16 0t16 0t16 0'/%3E%3C/g%3E%3C/svg%3E");
  --waves-attn: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='32' height='30'%3E%3Cg fill='none' stroke='%23b42a22' stroke-width='2.2'%3E%3Cpath d='M-16 4q8-4 16 0t16 0t16 0t16 0M-16 11.3q8-4 16 0t16 0t16 0t16 0M-16 18.6q8-4 16 0t16 0t16 0t16 0M-16 26q8-4 16 0t16 0t16 0t16 0'/%3E%3C/g%3E%3C/svg%3E");
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #121729; --sheet: #1a2036; --sheet-2: #20273f;
    --ink: #e7eaf3; --ink-2: #a5adc4;
    --rule: #2f3855; --rule-strong: #737e9e;
    --stamp: #b3a5f5; --stamp-hover: #cbc1f9; --stamp-ink: #121729; --stamp-wash: #b3a5f51f;
    --frank: #ff8f80; --frank-hover: #ffaa9e; --frank-wash: #ff8f801f;
    --ok: #6fd49c; --ok-wash: #6fd49c1a;
    --warn: #f0b552; --warn-wash: #f0b5521a;
    --focus: #cbc1f9;
    /* Selected for the dark sheet, not flipped: validated against #1a2036,
       CVD separation 22.0 (protan), both inside the dark lightness band. */
    --chart-1: #9a88ee; --chart-alert: #ef6a58;

    --guilloche: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='10'%3E%3Cg fill='none' stroke='%23263050' stroke-width='1'%3E%3Cpath d='M0 5c5-5 15-5 20 0s15 5 20 0'/%3E%3Cpath d='M0 5c5 5 15 5 20 0s15-5 20 0'/%3E%3C/g%3E%3C/svg%3E");
    --waves-ok: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='32' height='30'%3E%3Cg fill='none' stroke='%23b3a5f5' stroke-width='2.2'%3E%3Cpath d='M-16 4q8-4 16 0t16 0t16 0t16 0M-16 11.3q8-4 16 0t16 0t16 0t16 0M-16 18.6q8-4 16 0t16 0t16 0t16 0M-16 26q8-4 16 0t16 0t16 0t16 0'/%3E%3C/g%3E%3C/svg%3E");
    --waves-attn: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='32' height='30'%3E%3Cg fill='none' stroke='%23ff8f80' stroke-width='2.2'%3E%3Cpath d='M-16 4q8-4 16 0t16 0t16 0t16 0M-16 11.3q8-4 16 0t16 0t16 0t16 0M-16 18.6q8-4 16 0t16 0t16 0t16 0M-16 26q8-4 16 0t16 0t16 0t16 0'/%3E%3C/g%3E%3C/svg%3E");
  }
}

/* ----------------------------------------------------------------- base */
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; min-height: 100vh; background: var(--paper); color: var(--ink);
  font-family: var(--font); font-size: var(--t-base); line-height: var(--lh);
  -webkit-font-smoothing: antialiased; text-rendering: optimizeLegibility;
}
.shell { max-width: 64rem; margin: 0 auto; padding: var(--s6) var(--s5) var(--s8); }
.shell-wide { max-width: 76rem; }
h1 {
  font-size: var(--t-2xl); line-height: var(--lh-tight); font-weight: 750;
  letter-spacing: -.02em; margin: 0; text-wrap: balance;
}
h2 { font-size: var(--t-xl); line-height: 1.25; font-weight: 700; letter-spacing: -.01em; margin: var(--s7) 0 var(--s3); }
h3 { font-size: var(--t-md); line-height: 1.3; font-weight: 700; margin: 0; }
p { margin: 0 0 var(--s3); }
a { color: var(--stamp); text-decoration-thickness: 1px; text-underline-offset: .2em; }
a:hover { color: var(--stamp-hover); text-decoration-thickness: 2px; }
strong, b { font-weight: 700; }
code, .mono { font-family: var(--mono); font-size: .9em; overflow-wrap: anywhere; }
pre.script {
  margin: 0; padding: var(--s4); background: var(--sheet-2); border: 1px solid var(--rule);
  border-radius: var(--r-field); overflow-x: auto; white-space: pre-wrap;
  line-height: var(--lh); tab-size: 4;
}
code {
  background: var(--sheet-2); border: 1px solid var(--rule);
  padding: .05rem .3rem; border-radius: var(--r-stamp);
}
.muted { color: var(--ink-2); }
.small-text { font-size: var(--t-sm); }
.block { display: block; }
.sr-only {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0;
}
.skip {
  position: absolute; left: -9999px; top: var(--s2); z-index: 10;
  background: var(--sheet); color: var(--ink); padding: var(--s2) var(--s3);
  border: 2px solid var(--focus); border-radius: var(--r-field);
}
.skip:focus { left: var(--s4); }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
.danger:focus-visible { outline-color: var(--frank); }
hr { border: 0; border-top: 1px solid var(--rule); margin: var(--s5) 0; }
[hidden] { display: none !important; }

/* ------------------------------------------------------------- masthead */
.masthead { background: var(--sheet); border-bottom: 1px solid var(--rule); }
.masthead::after {
  /* The lining of a security envelope: you are on the private side. */
  content: ""; display: block; height: 10px;
  background: var(--guilloche) repeat-x 0 0 / 40px 10px, var(--paper);
  border-top: 1px solid var(--rule);
}
.masthead-in {
  max-width: 76rem; margin: 0 auto; padding: 0 var(--s5);
  display: flex; flex-wrap: wrap; align-items: stretch; gap: 0 var(--s6);
  min-height: 64px;
}
.brand {
  display: inline-flex; align-items: center; gap: var(--s2);
  color: var(--ink); text-decoration: none;
  font-size: var(--t-md); font-weight: 750; letter-spacing: -.01em;
}
.brand:hover { color: var(--ink); }
.mark { width: 44px; height: 26px; color: var(--stamp); flex: none; }
nav.main { display: flex; gap: var(--s1); }
nav.main a {
  display: flex; align-items: center; padding: 0 var(--s3);
  color: var(--ink-2); font-weight: 700; text-decoration: none;
  border-top: 3px solid transparent; border-bottom: 3px solid transparent;
}
nav.main a:hover { color: var(--ink); border-bottom-color: var(--rule-strong); }
nav.main a[aria-current="page"] { color: var(--ink); border-bottom-color: var(--stamp); }
.who {
  margin-left: auto; display: flex; align-items: center; gap: var(--s4);
  color: var(--ink-2); font-size: var(--t-sm);
}
.who-email { max-width: 22ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
form.inline { display: inline; margin: 0; }
button.linklike {
  background: none; border: 0; padding: 0; min-height: 0; font: inherit; font-weight: 700;
  color: var(--stamp); text-decoration: underline; text-underline-offset: .2em; cursor: pointer;
}
button.linklike:hover { background: none; color: var(--stamp-hover); }
@media (max-width: 50rem) {
  .masthead-in { gap: 0 var(--s4); padding: 0 var(--s4); }
  .brand { min-height: 56px; }
  .who { order: 2; }
  nav.main {
    order: 3; flex: 0 0 calc(100% + 2 * var(--s4)); overflow-x: auto; scrollbar-width: none;
    margin: 0 calc(-1 * var(--s4)); padding: 0 var(--s2);
    border-top: 1px solid var(--rule);
  }
  nav.main a { flex: 1 0 auto; justify-content: center; min-height: 46px; padding: 0 var(--s2); white-space: nowrap; }
  .who-email { display: none; }
  .shell { padding: var(--s5) var(--s4) var(--s7); }
}
@media (max-width: 26rem) {
  /* Five links (Admin for the owner) still fit a 360-pixel screen. */
  nav.main { gap: 0; padding: 0 var(--s1); }
  nav.main a { font-size: var(--t-sm); padding: 0 var(--s1); }
}

/* Signed out: the whole page is the envelope, the form is the letter. */
.outside { background: var(--guilloche) 0 0 / 40px 10px, var(--paper); }
.outside .masthead::after { display: none; }
.outside .shell { max-width: 32rem; padding-top: var(--s7); }
.outside main {
  background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--r-sheet);
  padding: var(--s6); box-shadow: 0 2px 0 var(--rule);
}
.outside main .sheet { border: 0; padding: 0; margin: var(--s4) 0 0; background: none; }
.outside main > :last-child { margin-bottom: 0; }
.outside main .sheet + p { margin-top: var(--s4); }
.outside main .form-foot:first-child { margin-top: 0; }
.outside .page-head { margin-bottom: var(--s4); }
@media (max-width: 30rem) { .outside main { padding: var(--s5); } }

/* ----------------------------------------------------------- page parts */
.page-head {
  display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between;
  gap: var(--s3) var(--s5); margin: 0 0 var(--s5);
}
.lead { color: var(--ink-2); margin: calc(-1 * var(--s3)) 0 var(--s5); }

/* Where a page sits, like the routing line of an address: each step a link
   back up, the page itself last and unlinked. */
.crumbs { margin: 0 0 var(--s2); font-size: var(--t-sm); }
.crumbs ol { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: var(--s1) 0; }
.crumbs li { display: inline-flex; align-items: center; color: var(--ink-2); min-width: 0; }
.crumbs li + li::before {
  content: ""; width: .45rem; height: .45rem; margin: 0 var(--s3) 0 var(--s2);
  border-top: 1.5px solid var(--rule-strong); border-right: 1.5px solid var(--rule-strong);
  transform: rotate(45deg); flex: none;
}
.crumbs a { color: var(--ink-2); font-weight: 700; text-decoration: none; }
.crumbs a:hover { color: var(--stamp); text-decoration: underline; }
.crumbs [aria-current] { color: var(--ink); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* The index of a long page: it stays in view while the page scrolls, and the
   section on screen is marked, so the way back up is never a long scroll. */
.jump {
  position: sticky; top: 0; z-index: 5; display: flex; gap: var(--s2);
  margin: 0 calc(-1 * var(--s2)) var(--s2); padding: var(--s2);
  background: var(--paper); overflow-x: auto; scrollbar-width: none;
}
.jump a {
  flex: none; padding: var(--s1) var(--s3); border-radius: 999px;
  color: var(--ink-2); font-size: var(--t-sm); font-weight: 700; text-decoration: none;
  white-space: nowrap; border: 1px solid var(--rule); background: var(--sheet);
}
.jump a:hover { color: var(--ink); border-color: var(--rule-strong); }
.jump a[aria-current="true"] { color: var(--stamp-ink); border-color: var(--stamp); background: var(--stamp); }
.jump + .part { margin-top: var(--s6); }
[id] { scroll-margin-top: 4.5rem; }
.section-head {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: var(--s2) var(--s4); margin: var(--s7) 0 var(--s3);
}
.section-head h2 { margin: 0; }
.sheet, .card {
  background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--r-sheet);
  padding: var(--s5); margin-bottom: var(--s5);
}
.sheet > :last-child, .card > :last-child { margin-bottom: 0; }
.sheet-head {
  display: flex; flex-wrap: wrap; gap: var(--s2) var(--s4);
  align-items: baseline; justify-content: space-between; margin-bottom: var(--s4);
}
.sheet-head h2, .sheet-head h3 { margin: 0; }
.kv { margin: 0; }
.kv dt { color: var(--ink-2); font-size: var(--t-xs); font-weight: 700; }
.kv dd { margin: 0 0 var(--s3); }

/* -------------------------------------------------------------- buttons */
button, .btn {
  display: inline-flex; align-items: center; justify-content: center; gap: .45rem;
  min-height: 44px; padding: .55rem 1.1rem; margin: 0;
  font: inherit; font-size: var(--t-base); font-weight: 700; line-height: 1.2;
  text-decoration: none; cursor: pointer;
  border: 1.5px solid var(--stamp); border-radius: var(--r-button);
  background: var(--stamp); color: var(--stamp-ink);
}
button:hover, .btn:hover { background: var(--stamp-hover); border-color: var(--stamp-hover); color: var(--stamp-ink); }
button:active, .btn:active { transform: translateY(1px); }
.secondary { background: var(--sheet); color: var(--ink); border-color: var(--rule-strong); }
.secondary:hover { background: var(--sheet-2); color: var(--ink); border-color: var(--ink-2); }
.danger { background: var(--sheet); color: var(--frank); border-color: var(--frank); }
.danger:hover { background: var(--frank-wash); color: var(--frank-hover); border-color: var(--frank-hover); }
button:disabled, .btn[aria-disabled="true"] { opacity: .55; cursor: not-allowed; transform: none; }
.small { min-height: 36px; padding: .35rem .75rem; font-size: var(--t-sm); white-space: nowrap; }
/* A destructive action repeated on every row: red words, no red box, until
   it is pointed at. The confirmation page still guards it. */
.danger.quiet { border-color: transparent; background: transparent; }
.danger.quiet:hover, .danger.quiet:focus-visible { border-color: var(--frank); background: var(--frank-wash); }
.secondary.quiet { border-color: transparent; background: transparent; color: var(--stamp); }
.secondary.quiet:hover { border-color: var(--rule-strong); background: var(--sheet); color: var(--stamp-hover); }
@media (pointer: coarse) { button.small, .btn.small { min-height: 44px; padding-inline: .9rem; } }
.actions { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: center; }
.actions form { margin: 0; }
.actions .push { margin-left: auto; }
.actions + p { margin-top: var(--s4); }
td .actions { flex-wrap: nowrap; justify-content: flex-end; }
@media (max-width: 40rem) {
  td .actions { justify-content: flex-start; flex-wrap: wrap; }
  .actions .push { margin-left: 0; }
}

/* ------------------------------------------------------ rubber stamps */
.badge {
  display: inline-flex; align-items: center; gap: .3rem;
  font-size: var(--t-xs); font-weight: 700; line-height: 1.2; letter-spacing: .01em;
  padding: .2rem .45rem; border: 1.5px solid currentColor; border-radius: var(--r-stamp);
  white-space: nowrap; vertical-align: .1em;
}
.badge-read, .badge-good { color: var(--ok); background: var(--ok-wash); }
.badge-write, .badge-attn { color: var(--warn); background: var(--warn-wash); }
.badge-bad { color: var(--frank); background: var(--frank-wash); }
.badge-default { color: var(--stamp); background: var(--stamp-wash); }
.badge-idle { color: var(--ink-2); border-style: dashed; }

/* ---------------------------------------------------------------- forms */
form { margin: 0; }
label { display: block; margin-top: var(--s4); font-weight: 700; }
.hint { display: block; font-weight: 400; color: var(--ink-2); font-size: var(--t-sm); }
input, select, textarea {
  width: 100%; padding: .55rem .65rem; margin-top: var(--s1);
  font: inherit; font-size: var(--t-base); font-weight: 400;
  color: var(--ink); background: var(--sheet);
  border: 1px solid var(--rule-strong); border-radius: var(--r-field);
}
::placeholder { color: var(--ink-2); opacity: .75; }

/* A box on a paper form: the caption sits in the corner, the answer under it,
   and the whole box is the thing you click. */
.field {
  display: flex; flex-direction: column; margin-top: var(--s3);
  padding: var(--s2) var(--s3) 0; background: var(--sheet);
  border: 1px solid var(--rule-strong); border-radius: var(--r-field);
  font-size: var(--t-sm); font-weight: 700; color: var(--ink-2); cursor: text;
}
.field:hover { border-color: var(--ink-2); }
.field:focus-within { border-color: var(--stamp); box-shadow: 0 0 0 1px var(--stamp); }
.field > label { margin: 0; font-weight: 700; color: var(--ink-2); cursor: text; }
.field .hint { order: 3; font-size: var(--t-xs); margin: 0 0 var(--s2); line-height: 1.4; }
.field input, .field select, .field textarea {
  order: 2; margin: 0; padding: var(--s1) 0 var(--s2);
  border: 0; border-radius: 0; background: transparent; color: var(--ink);
  font-size: var(--t-base); font-weight: 400;
}
.field input:focus, .field select:focus, .field textarea:focus { outline: none; }
.field input:disabled { color: var(--ink-2); }
.field select { cursor: pointer; }

.check {
  display: flex; gap: var(--s3); align-items: flex-start;
  margin-top: var(--s3); font-weight: 400; cursor: pointer;
}
.check input {
  width: 1.25rem; height: 1.25rem; flex: none; margin: .15rem 0 0;
  accent-color: var(--stamp); cursor: pointer;
}
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 var(--s3); }
@media (max-width: 40rem) { .grid { grid-template-columns: 1fr; } }
/* One server per line: its name, then the port and the security that go with it. */
.server { display: grid; grid-template-columns: minmax(0, 1fr) 7rem 12rem; gap: 0 var(--s3); }
.server-name { padding: 0; margin: 0; font-size: var(--t-sm); font-weight: 700; color: var(--ink); }
@media (max-width: 40rem) {
  .server { grid-template-columns: 1fr 1fr; }
  .server > :first-child { grid-column: 1 / -1; }
}
.scope[data-inactive] > :not(legend):not(.inactive-note) { opacity: .5; }
.inactive-note { font-size: var(--t-sm); font-weight: 700; color: var(--ink-2); margin: var(--s2) 0 0; }
.check:has(input:disabled) { opacity: .55; cursor: not-allowed; }
.check:has(input:disabled) input { cursor: not-allowed; }
.check[data-inactive], .field[data-inactive] { opacity: .55; }
.server-group { border: 0; margin: 0; padding: 0; min-width: 0; }
.server-group + .server-group { margin-top: var(--s4); }
.check input[type="radio"] { border-radius: 50%; }
.row { display: flex; gap: var(--s2); align-items: stretch; flex-wrap: wrap; }
.row > * { flex: 1 1 14rem; }
.row > button, .row > .btn { flex: 0 0 auto; margin-top: var(--s3); }
fieldset {
  border: 1px solid var(--rule); border-radius: var(--r-sheet); background: var(--sheet);
  padding: var(--s3) var(--s5) var(--s5); margin: var(--s5) 0;
}
legend { font-weight: 700; padding: 0 var(--s2); margin-left: calc(-1 * var(--s2)); }
/* The permission slip: perforated, because it is the part you decide on. */
.scope { border: 1.5px dashed var(--rule-strong); }
details {
  border: 1px solid var(--rule); border-radius: var(--r-sheet); background: var(--sheet);
  padding: 0 var(--s5); margin: var(--s5) 0;
}
details[open] { padding-bottom: var(--s5); }
details > summary { cursor: pointer; font-weight: 700; padding: var(--s4) 0; }
details > summary:hover { color: var(--stamp); }
.sheet > h2:first-child, fieldset > h2:first-child { margin-top: 0; }
.form-foot { display: flex; flex-wrap: wrap; gap: var(--s3) var(--s5); align-items: center; margin-top: var(--s5); }
.form-foot .muted { margin: 0; font-size: var(--t-sm); flex: 1 1 18rem; }

/* -------------------------------------------------------------- notices */
.notice {
  padding: var(--s3) var(--s4); margin: 0 0 var(--s5);
  border: 1px solid var(--rule); border-left-width: 5px; border-radius: var(--r-sheet);
  background: var(--sheet); color: var(--ink);
}
.notice-error { border-color: var(--frank); background: var(--frank-wash); }
.notice-ok { border-color: var(--ok); background: var(--ok-wash); }
.notice-warn { border-color: var(--warn); background: var(--warn-wash); }
.notice-info { border-color: var(--rule-strong); background: var(--sheet-2); }
.status { margin: var(--s2) 0 0; font-size: var(--t-sm); font-weight: 700; }
.status:empty { display: none; }
.status-error { color: var(--frank); }
.status-ok { color: var(--ok); }
.status-busy { color: var(--ink-2); }

/* ------------------------------------------------------------ registers */
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
caption { text-align: left; }
th, td {
  text-align: left; padding: var(--s3) var(--s3);
  border-bottom: 1px solid var(--rule); vertical-align: top;
}
th:first-child, td:first-child { padding-left: 0; }
th:last-child, td:last-child { padding-right: 0; }
thead th {
  font-size: var(--t-xs); color: var(--ink-2); font-weight: 700;
  border-bottom: 1.5px solid var(--rule-strong); padding-top: 0;
}
tbody tr:last-child td, tbody tr:last-child th { border-bottom: 0; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
th.num { text-align: right; }
/* The activity register, one day at a time. */
tr.day th {
  padding: var(--s5) 0 var(--s2); font-size: var(--t-sm); color: var(--ink);
  border-bottom: 1.5px solid var(--rule-strong); background: var(--sheet);
}
tbody:first-of-type tr.day th { padding-top: var(--s2); }
.stack tbody td .label { display: none; }
@media (max-width: 40rem) {
  .stack thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .stack tbody tr { display: block; border-bottom: 1px solid var(--rule); padding: var(--s3) 0; }
  .stack tbody tr:last-child { border-bottom: 0; }
  .stack tbody tr.day { padding: 0; border-bottom: 0; }
  .stack tbody tr.day th { display: block; }
  .stack tbody td { display: block; border: 0; padding: var(--s1) 0; }
  .stack tbody td.num { text-align: left; }
  .stack tbody td .label {
    display: inline-block; min-width: 5.5rem; color: var(--ink-2);
    font-size: var(--t-xs); font-weight: 700;
  }
  /* The first cell names itself (an address, a time): its label is for
     screen readers only, where the hidden header no longer reaches. */
  .stack tbody td:first-child .label {
    position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); min-width: 0;
  }
}
.meta {
  display: flex; flex-wrap: wrap; gap: var(--s1) var(--s4); margin: var(--s1) 0 0;
  font-size: var(--t-sm); color: var(--ink-2);
}
.meta div { display: flex; gap: var(--s1); min-width: 0; }
.meta dt { font-weight: 700; }
.meta dd { margin: 0; overflow-wrap: anywhere; }
.meta .mono { font-size: .95em; color: var(--ink); }
.note { margin: var(--s1) 0 0; font-size: var(--t-sm); color: var(--ink-2); }

/* --------------------------------------------------------------- charts */
.chart { margin: 0; min-width: 0; }
.chart figcaption {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: 0 var(--s3); margin-bottom: var(--s4);
  font-size: var(--t-base); font-weight: 700; color: var(--ink);
}
.chart figcaption .sub { font-size: var(--t-sm); font-weight: 400; color: var(--ink-2); }
.legend {
  display: flex; flex-wrap: wrap; gap: var(--s4); align-items: center;
  color: var(--ink-2); font-size: var(--t-sm); margin: calc(-1 * var(--s2)) 0 var(--s4);
}
.key { width: 10px; height: 10px; border-radius: 2px; display: inline-block; margin-right: .4rem; vertical-align: -1px; }
.key-ok { background: var(--chart-1); }
.key-alert { background: var(--chart-alert); }

/* Columns: a stack per day, magnitudes carried by the vN classes below. */
.plot { display: grid; grid-template-columns: auto 1fr; grid-template-rows: 170px auto; column-gap: var(--s3); }
.scale {
  grid-row: 1; display: flex; flex-direction: column; justify-content: space-between;
  color: var(--ink-2); font-size: var(--t-xs); text-align: right;
  font-variant-numeric: tabular-nums; margin: -.5em 0;
}
.cols {
  grid-row: 1; grid-column: 2; display: flex; align-items: flex-end; gap: 2px;
  border-bottom: 1px solid var(--rule-strong);
  background-image: linear-gradient(var(--rule), var(--rule)), linear-gradient(var(--rule), var(--rule));
  background-size: 100% 1px, 100% 1px; background-position: 0 0, 0 50%; background-repeat: no-repeat;
}
.slot { position: relative; flex: 1; height: 100%; display: flex; align-items: flex-end; justify-content: center; }
.col { position: relative; display: flex; flex-direction: column; justify-content: flex-end; width: 72%; max-width: 18px; }
.seg { display: block; width: 100%; }
.seg-ok { background: var(--chart-1); }
.seg-alert { background: var(--chart-alert); border-radius: 3px 3px 0 0; }
.seg.capped { border-radius: 3px 3px 0 0; }
.seg.gapped { margin-bottom: 2px; }  /* surface, not a stroke, does the separating */
.slot:hover .seg { filter: brightness(1.15); }
.slot:hover { background: var(--stamp-wash); }
.col-value {
  position: absolute; bottom: 100%; left: 50%; transform: translateX(-50%);
  margin-bottom: var(--s1); color: var(--ink); font-size: var(--t-xs); font-weight: 700;
  font-variant-numeric: tabular-nums; white-space: nowrap;
}
.axis { grid-row: 2; grid-column: 2; display: flex; gap: 2px; margin-top: var(--s2); color: var(--ink-2); font-size: var(--t-xs); }
.axis .tick { flex: 1; text-align: center; font-variant-numeric: tabular-nums; white-space: nowrap; }

/* A ranking: the name and its count on one line, the bar under them. */
.ranks { list-style: none; margin: 0; padding: 0; display: grid; gap: var(--s3); }
.rank { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--s1) var(--s3); align-items: baseline; }
.rank-label { color: var(--ink); font-size: var(--t-sm); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rank-value { color: var(--ink); font-size: var(--t-sm); font-weight: 700; font-variant-numeric: tabular-nums; }
.rank-note { color: var(--ink-2); font-weight: 400; margin-left: var(--s2); }
.rank-track { grid-column: 1 / -1; display: block; height: 6px; background: var(--sheet-2); border-radius: 3px; }
/* Admin: how far an index has read, as a bar above its count in words. */
.progress {
  display: block; width: 100%; min-width: 6rem; max-width: 14rem; height: 6px;
  margin: 6px 0 4px; background: var(--sheet-2); border-radius: 3px; overflow: hidden;
}
.lede { margin: 0 0 var(--s4); color: var(--ink); font-size: var(--t-md); max-width: 70ch; }
.refresh-note { margin: calc(-1 * var(--s3)) 0 var(--s4); }
.bar { display: block; height: 100%; background: var(--chart-1); border-radius: 3px; }
.c-ok { fill: var(--chart-1); }
.c-spark { width: 112px; height: 22px; vertical-align: middle; }
.chart-note { margin: var(--s3) 0 0; font-size: var(--t-sm); color: var(--ink-2); }
/* A count over time: the SVG stretches, the stroke stays 2px. */
.line-plot { grid-template-rows: 180px auto; }
.line-svg {
  grid-row: 1; grid-column: 2; display: block; width: 100%; height: 180px;
  border-bottom: 1px solid var(--rule-strong); overflow: visible;
}
.c-line {
  fill: none; stroke: var(--chart-1); stroke-width: 2; vector-effect: non-scaling-stroke;
  stroke-linejoin: round; stroke-linecap: round;
}
.c-area { fill: var(--chart-1); opacity: .1; }
.hit { fill: transparent; }
.hit:hover { fill: var(--chart-1); opacity: .1; }
.axis-ends { justify-content: space-between; }

/* Weekday by hour: one hue, lighter to darker. */
.heat { border-collapse: separate; border-spacing: 2px; table-layout: fixed; }
@media (max-width: 26rem) { .heat { border-spacing: 1px; } .heat tbody th { width: 2.2rem; } }
table.heat th, table.heat td { padding: 0; border: 0; vertical-align: middle; }
.heat thead th { font-weight: 400; font-variant-numeric: tabular-nums; }
.heat tbody th { width: 2.6rem; font-size: var(--t-xs); color: var(--ink-2); font-weight: 400; }
.heat thead th:first-child { width: 2.6rem; }
.heat td { height: 18px; border-radius: 2px; background: var(--sheet-2); }
.heat .h1, .heat-key .h1 { background: color-mix(in oklab, var(--chart-1) 20%, var(--sheet)); }
.heat .h2, .heat-key .h2 { background: color-mix(in oklab, var(--chart-1) 40%, var(--sheet)); }
.heat .h3, .heat-key .h3 { background: color-mix(in oklab, var(--chart-1) 60%, var(--sheet)); }
.heat .h4, .heat-key .h4 { background: color-mix(in oklab, var(--chart-1) 80%, var(--sheet)); }
.heat .h5, .heat-key .h5 { background: var(--chart-1); }
.heat-key { display: inline-flex; align-items: center; gap: 3px; margin-left: auto; }
.heat-key span { display: inline-block; width: 12px; height: 12px; border-radius: 2px; }
.heat-key span:first-child { margin-left: var(--s1); }
.heat-key span:last-child { margin-right: var(--s1); }
/* Themes as a cloud: one hue for the biggest, the inks for the rest. */
.cloud {
  display: flex; flex-wrap: wrap; justify-content: center; align-items: center;
  gap: .15em .5em; list-style: none; margin: 0; padding: var(--s3) 0;
  font-size: 1rem; line-height: 1.1; text-align: center;
}
@media (max-width: 40rem) { .cloud { font-size: .8rem; } }
/* Each name keeps its width; only a name wider than the panel wraps. */
/* Each name keeps its width, and room around it in its own size. */
.cloud li { flex: 0 0 auto; max-width: 100%; margin: 0; padding: 0 .3em; overflow-wrap: break-word; cursor: default; }
.cloud .sep { color: var(--ink-2); font-weight: 400; opacity: .6; }
.cloud li:hover { text-decoration: underline; text-underline-offset: .15em; }
.cloud .size1 { font-size: .85em; color: var(--ink-2); }
.cloud .size2 { font-size: 1em; color: var(--ink-2); }
.cloud .size3 { font-size: 1.3em; color: var(--ink); }
.cloud .size4 { font-size: 1.65em; color: var(--ink); font-weight: 600; }
.cloud .size5 { font-size: 2.1em; color: var(--chart-1); font-weight: 700; }
.cloud .size6 { font-size: 2.7em; color: var(--chart-1); font-weight: 700; letter-spacing: -.01em; }
@media (forced-colors: active) {
  .seg-ok, .bar, .c-ok { background: CanvasText; fill: CanvasText; }
  .c-line { stroke: CanvasText; }
  .heat td { forced-color-adjust: none; }
  .seg-alert { background: Highlight; }
}

/* ------------------------------------------------------------ dashboard */
/* The verdict, stamped: a postmark with the time it was made, and its
   cancellation lines running out under the sentence. */
.verdict {
  display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: center;
  gap: 0 var(--s5); margin: 0 0 var(--s6); color: var(--stamp);
}
.verdict-attn { color: var(--frank); }
.postmark { width: 136px; height: 136px; transform: rotate(-8deg); animation: stamp .45s cubic-bezier(.2, .9, .3, 1.2) both; }
.postmark text { fill: currentColor; font-family: var(--font); font-weight: 700; }
.pm-ring { font-size: 10.5px; letter-spacing: .12em; }
.pm-day { font-size: 34px; font-weight: 800; letter-spacing: -.02em; }
.pm-month { font-size: 11.5px; letter-spacing: .04em; }
.verdict h1 { color: var(--ink); max-width: 24ch; }
.waves {
  height: 30px; margin: var(--s3) 0 var(--s3) calc(-1 * var(--s7));
  background: var(--waves-ok) repeat-x 0 0 / 32px 30px;
  animation: cancel .7s .2s ease-out both;
}
.verdict-attn .waves { background-image: var(--waves-attn); }
.verdict-note { color: var(--ink-2); margin: 0; }
@keyframes stamp {
  from { opacity: 0; transform: rotate(-16deg) scale(1.3); }
  60% { opacity: 1; transform: rotate(-7deg) scale(.96); }
  to { opacity: 1; transform: rotate(-8deg) scale(1); }
}
@keyframes cancel { from { clip-path: inset(0 100% 0 0); } to { clip-path: inset(0 0 0 0); } }
@media (max-width: 40rem) {
  .verdict { grid-template-columns: auto minmax(0, 1fr); gap: 0 var(--s4); }
  .postmark { width: 88px; height: 88px; }
  .verdict h1 { font-size: var(--t-xl); }
  .waves { height: 22px; background-size: 24px 22px; margin-left: calc(-1 * var(--s6)); }
}

/* Figures: a ledger line. The rule above each one ties the caption, the
   figure and its note together; nothing boxes them in. */
.figures {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(12rem, 100%), 1fr));
  gap: var(--s5) var(--s5); margin: 0 0 var(--s6);
}
.figure { display: flex; flex-direction: column; margin: 0; padding-top: var(--s3); border-top: 2px solid var(--ink); }
.figure dt { font-size: var(--t-sm); font-weight: 700; color: var(--ink-2); }
.figure dd { margin: 0; }
.figure .figure-value {
  margin: var(--s1) 0 var(--s1);
  font-size: 2rem; font-weight: 750; line-height: 1.1; letter-spacing: -.02em;
  font-variant-numeric: tabular-nums;
}
.figure-note { color: var(--ink-2); font-size: var(--t-sm); }
.figure-alert { border-top-color: var(--frank); }
@media (max-width: 40rem) {
  .figures { grid-template-columns: 1fr 1fr; gap: var(--s4) var(--s4); }
  .figure .figure-value { font-size: 1.625rem; }
}

/* A part of a long page: its heading, an optional link, then panels. */
.part { margin-top: var(--s8); }
.part:first-child { margin-top: 0; }
.part-head {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: var(--s2) var(--s4); margin: 0 0 var(--s4);
}
.part-head h2 { margin: 0; font-size: var(--t-xl); }
.part-head a { font-weight: 700; }
.part > .lead { margin: calc(-1 * var(--s2)) 0 var(--s4); }
.panel-title { margin: 0 0 var(--s4); font-size: var(--t-base); line-height: 1.3; }
/* Panels sit two by two on a wide screen; a time series takes the full row. */
.panels { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); }
@media (min-width: 56rem) {
  .panels { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .panels > .wide { grid-column: 1 / -1; }
}
.panel {
  background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--r-sheet);
  padding: var(--s5); min-width: 0;
}
.panel > :last-child { margin-bottom: 0; }
.panel > .muted:only-child { margin: 0; }
.panel-empty { color: var(--ink-2); margin: 0; }

/* The dashboard's views: overview, mail, calendars. */
.tabs {
  display: flex; gap: var(--s1); margin: 0 0 var(--s6); border-bottom: 1px solid var(--rule);
  overflow-x: auto; scrollbar-width: none;
}
.tabs a {
  flex: none; padding: var(--s2) var(--s3) var(--s3); margin-bottom: -1px;
  color: var(--ink-2); font-weight: 700; text-decoration: none; white-space: nowrap;
  border-bottom: 3px solid transparent;
}
.tabs a:hover { color: var(--ink); border-bottom-color: var(--rule-strong); }
.tabs a[aria-current="page"] { color: var(--ink); border-bottom-color: var(--stamp); }
.more { margin: var(--s4) 0 0; font-weight: 700; }

.dash-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0 var(--s5); align-items: start; }
@media (min-width: 56rem) {
  .dash-grid { grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); }
  .dash-grid.even { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
}
.dash-grid > section > .section-head { margin-top: var(--s6); }
.health th[scope="row"] { color: var(--ink); font-weight: 700; }
.health th .block { font-weight: 400; }
.health td { vertical-align: middle; }
.spark-cell { white-space: nowrap; }
.feed { list-style: none; margin: 0; padding: 0; }
.feed li { padding: var(--s3) 0; border-bottom: 1px solid var(--rule); }
.feed li:first-child { padding-top: 0; }
.feed li:last-child { border-bottom: 0; padding-bottom: 0; }
.feed .badge { margin-right: var(--s1); }
.feed-main { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: center; }
.feed-sub { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 var(--s3); font-size: var(--t-sm); color: var(--ink-2); margin-top: var(--s1); }
.feed-more { margin: var(--s4) 0 0; }
.steps { padding-left: 1.4rem; margin: var(--s4) 0 var(--s5); }
.steps li { margin-bottom: var(--s3); padding-left: var(--s1); }
.steps li::marker { font-weight: 800; color: var(--stamp); }
@media (max-width: 40rem) {
  .health thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .health tr { display: grid; grid-template-columns: 1fr auto; gap: var(--s1) var(--s3); padding: var(--s3) 0; border-bottom: 1px solid var(--rule); }
  .health tr:last-child { border-bottom: 0; }
  .health th, .health td { border: 0; padding: 0; }
  .health td.num { display: none; }
}

/* ----------------------------------------------------------- connectors */
.connector { padding: 0; }
.connector > .sheet-head {
  padding: var(--s4) var(--s5); margin: 0; border-bottom: 1px solid var(--rule);
}
.connector-body { padding: var(--s2) var(--s5) var(--s3); }
.connector-body h3 { font-size: var(--t-sm); color: var(--ink-2); margin: var(--s4) 0 0; }
.connector-foot {
  display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--s3);
  padding: var(--s4) var(--s5); border-top: 1px solid var(--rule); background: var(--sheet-2);
  border-radius: 0 0 var(--r-sheet) var(--r-sheet);
}
.connector-foot .actions { gap: var(--s2) var(--s2); }
.connector-foot .manage { gap: 0; }
.vitals { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2) var(--s4); font-size: var(--t-sm); color: var(--ink-2); }
.connector .notice { margin: var(--s4) 0 var(--s2); }
.connector-body .table-wrap + .table-wrap { margin-top: var(--s5); }
.connector thead th:nth-child(1) { width: 50%; }
.connector thead th:nth-child(2) { width: 18%; }

/* The connection slip: what to copy into the agent, box by box. */
.slip { margin: 0 0 var(--s4); display: grid; gap: 0; border: 1px solid var(--rule-strong); border-radius: var(--r-field); overflow: hidden; }
.slip > div { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--s1) var(--s3); padding: var(--s3) var(--s4); background: var(--sheet); }
.slip > div + div { border-top: 1px solid var(--rule); }
.slip dt { grid-column: 1 / -1; font-size: var(--t-xs); font-weight: 700; color: var(--ink-2); }
.slip dt label { margin: 0; font-weight: 700; }
.slip dd { margin: 0; display: contents; }
.slip code { background: none; border: 0; padding: 0; font-size: var(--t-base); color: var(--ink); }
pre.script code {
  display: block; background: none; border: 0; padding: 0;
  font-size: var(--t-sm); color: var(--ink); overflow-wrap: anywhere;
}
.field textarea { resize: vertical; min-height: 10rem; line-height: var(--lh); tab-size: 4; }
.rules-list { margin-top: var(--s6); }
.rules-form .actions { margin-top: var(--s3); }
.rules-help { margin: var(--s4) 0; }
.rules-help summary { cursor: pointer; font-weight: 700; }
.rules-help p { margin-top: var(--s3); }

/* ---------------------------------------------------------------- admin */
.facts {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr));
  gap: var(--s3) var(--s5); margin: 0 0 var(--s5);
}
.facts div { border-left: 2px solid var(--rule-strong); padding-left: var(--s3); }
.facts dt { font-size: var(--t-xs); font-weight: 700; color: var(--ink-2); }
.facts dd { margin: var(--s1) 0 0; font-variant-numeric: tabular-nums; }
.tags { display: inline-flex; flex-wrap: wrap; gap: var(--s1); margin-left: var(--s2); vertical-align: middle; }
.tags:empty { display: none; }
a.strong { font-weight: 700; }
.lead .badge { margin-right: var(--s2); }
.register td { vertical-align: top; }
.register .actions { justify-content: flex-end; }
@media (max-width: 40rem) {
  .register td.num { text-align: left; }
  .register .actions { justify-content: flex-start; }
}

/* ----------------------------------------------------------------- misc */
.filters { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: stretch; margin: 0 0 var(--s4); }
.filters.period { margin-bottom: var(--s2); }
.filters.period + p { margin-bottom: var(--s6); }
.filters .field { margin: 0; flex: 1 1 9rem; }
.filters .field-narrow { flex: 0 1 6rem; }
.filters .actions { align-self: center; }
/* One setting and its button, side by side. */
.setting { display: flex; flex-wrap: wrap; gap: var(--s3); align-items: center; margin: var(--s5) 0 var(--s2); }
.setting .field { margin: 0; flex: 0 1 14rem; }
.secret {
  display: flex; gap: var(--s2); align-items: center; flex-wrap: wrap;
  background: var(--sheet-2); border: 1px solid var(--rule); border-radius: var(--r-field); padding: var(--s2) var(--s3);
}
.secret code { background: transparent; border: 0; padding: 0; }
.spin {
  width: 1em; height: 1em; border: 2px solid currentColor; border-right-color: transparent;
  border-radius: 50%; display: inline-block; animation: spin .7s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) {
  .spin, .postmark, .waves { animation: none; }
  button:active, .btn:active { transform: none; }
}
"""

APP_JS = """
'use strict';

// --- helpers ---------------------------------------------------------------
function $(id) { return document.getElementById(id); }

function setStatus(id, message, kind) {
  const node = $(id);
  if (!node) return;
  node.textContent = message || '';
  node.className = 'status' + (kind ? ' status-' + kind : '');
}

function busy(button, label) {
  if (!button) return function () {};
  const original = button.innerHTML;
  button.disabled = true;
  button.innerHTML = '<span class="spin" aria-hidden="true"></span>' + label;
  return function restore() { button.disabled = false; button.innerHTML = original; };
}

async function postJSON(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  const payload = await response.json().catch(function () { return {}; });
  if (!response.ok) throw new Error(payload.error || ('HTTP ' + response.status));
  return payload;
}

function b64urlToBuf(value) {
  value = value.replace(/-/g, '+').replace(/_/g, '/');
  const pad = value.length % 4;
  if (pad) value += '='.repeat(4 - pad);
  const binary = atob(value);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
  return out.buffer;
}

function bufToB64url(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\\+/g, '-').replace(/\\//g, '_').replace(/=+$/, '');
}

function fields(names) {
  const out = {};
  for (const name of names) {
    const node = $(name);
    if (!node) continue;
    out[name] = node.type === 'checkbox' ? node.checked : node.value.trim();
  }
  return out;
}

// --- passkeys --------------------------------------------------------------
function passkeySupport() {
  if (!window.isSecureContext) {
    return 'Passkeys need a secure page. Open this over https, or on ' +
           'http://localhost while you are setting it up.';
  }
  if (!window.PublicKeyCredential || !navigator.credentials) {
    return 'This browser has no passkey support. Try Safari, Chrome, Edge or Firefox.';
  }
  return '';
}

function passkeyError(error) {
  const name = error && error.name;
  if (name === 'NotAllowedError') return 'That was cancelled, or it timed out. Try again.';
  if (name === 'InvalidStateError') return 'This device already has a passkey for this account. Sign in instead.';
  if (name === 'SecurityError') return 'The page address does not match the passkey. Open the gateway on its usual https address.';
  return (error && error.message) || 'Something went wrong.';
}

async function doRegister(button) {
  const unsupported = passkeySupport();
  if (unsupported) { setStatus('err', unsupported, 'error'); return; }
  const email = ($('email') || {}).value;
  const code = ($('code') || {}).value;
  const invite = ($('invite') || {}).value || '';
  if (!email || !email.trim()) { setStatus('err', 'Enter your email address.', 'error'); return; }
  setStatus('err', '');
  const restore = busy(button, 'Waiting for your passkey');
  try {
    const options = await postJSON('/webauthn/register/begin',
      { email: email.trim(), code: code ? code.trim() : '', invite: invite });
    options.challenge = b64urlToBuf(options.challenge);
    options.user.id = b64urlToBuf(options.user.id);
    for (const credential of options.excludeCredentials || []) credential.id = b64urlToBuf(credential.id);
    const created = await navigator.credentials.create({ publicKey: options });
    await postJSON('/webauthn/register/complete', {
      credential: {
        id: created.id, rawId: bufToB64url(created.rawId), type: created.type,
        clientExtensionResults: created.getClientExtensionResults ? created.getClientExtensionResults() : {},
        response: {
          clientDataJSON: bufToB64url(created.response.clientDataJSON),
          attestationObject: bufToB64url(created.response.attestationObject),
          transports: created.response.getTransports ? created.response.getTransports() : [],
        },
      },
    });
    location.href = document.body.dataset.after || '/';
  } catch (error) {
    restore();
    setStatus('err', passkeyError(error), 'error');
  }
}

async function passkeyAssertion(beginUrl, completeUrl) {
  const options = await postJSON(beginUrl, {});
  options.challenge = b64urlToBuf(options.challenge);
  for (const credential of options.allowCredentials || []) credential.id = b64urlToBuf(credential.id);
  const assertion = await navigator.credentials.get({ publicKey: options });
  const response = assertion.response;
  await postJSON(completeUrl, {
    credential: {
      id: assertion.id, rawId: bufToB64url(assertion.rawId), type: assertion.type,
      clientExtensionResults: assertion.getClientExtensionResults ? assertion.getClientExtensionResults() : {},
      response: {
        clientDataJSON: bufToB64url(response.clientDataJSON),
        authenticatorData: bufToB64url(response.authenticatorData),
        signature: bufToB64url(response.signature),
        userHandle: response.userHandle ? bufToB64url(response.userHandle) : null,
      },
    },
  });
}

async function doLogin(button) {
  const unsupported = passkeySupport();
  if (unsupported) { setStatus('err', unsupported, 'error'); return; }
  setStatus('err', '');
  const restore = busy(button, 'Waiting for your passkey');
  try {
    await passkeyAssertion('/webauthn/login/begin', '/webauthn/login/complete');
    location.href = '/';
  } catch (error) {
    restore();
    setStatus('err', passkeyError(error), 'error');
  }
}

async function revealSecret(button) {
  const unsupported = passkeySupport();
  if (unsupported) { setStatus('copy-status', unsupported, 'error'); return; }
  setStatus('copy-status', '');
  const restore = busy(button, 'Waiting for your passkey');
  try {
    await passkeyAssertion('/webauthn/reauth/begin', '/webauthn/reauth/complete');
    location.reload();
  } catch (error) {
    restore();
    setStatus('copy-status', passkeyError(error), 'error');
  }
}

// --- mailbox form ----------------------------------------------------------
const MAILBOX_FIELDS = ['address', 'secret', 'imap_host', 'imap_port', 'imap_security',
  'imap_username', 'smtp_host', 'smtp_port', 'smtp_security', 'smtp_username',
  'auth', 'oauth_provider', 'oauth_client_id', 'oauth_client_secret', 'oauth_tenant',
  'verify_ssl', 'sieve', 'sieve_host', 'sieve_port', 'sieve_security',
  'connection_id', 'account_id'];

async function detectSettings(button) {
  const address = ($('address') || {}).value;
  if (!address || !address.trim()) {
    setStatus('probe', 'Enter the address first.', 'error');
    return;
  }
  const restore = busy(button, 'Looking up');
  setStatus('probe', 'Looking up this provider...', 'busy');
  try {
    const found = await postJSON('/discover', { address: address.trim() });
    if (!found.found) {
      setStatus('probe', 'No published settings for this domain. Fill the servers in by hand.', 'error');
      return;
    }
    const settings = found.settings;
    const assign = { imap_host: settings.imap_host, imap_port: settings.imap_port,
      imap_security: settings.imap_security, smtp_host: settings.smtp_host,
      smtp_port: settings.smtp_port, smtp_security: settings.smtp_security };
    for (const key in assign) { const node = $(key); if (node && assign[key] != null) node.value = assign[key]; }
    const where = settings.provider_name ? (settings.provider_name + ' settings') : 'Settings';
    setStatus('probe', where + ' filled in (source: ' + settings.source + '). Now enter the password.', 'ok');
    const note = $('provider_note');
    if (note) {
      const notes = (settings.notes || []).join(' ');
      note.textContent = notes;
      note.hidden = !notes;
    }
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

async function testMailbox(button) {
  const restore = busy(button, 'Testing');
  setStatus('probe', 'Connecting to IMAP and SMTP. This can take up to a minute.', 'busy');
  try {
    const result = await postJSON('/test', fields(MAILBOX_FIELDS));
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

function onAuthChange() {
  const select = $('auth');
  if (!select) return;
  const oauth = select.value === 'xoauth2';
  const panel = $('oauth_fields');
  if (panel) panel.hidden = !oauth;
  const label = $('secret_label_text');
  if (label) label.textContent = oauth ? 'OAuth refresh token' : 'Password or app password';
}

// --- calendar form ---------------------------------------------------------
const CALENDAR_FIELDS = ['address', 'secret', 'url', 'username', 'timezone', 'default_calendar',
  'default_task_list', 'connection_id', 'calendar_id'];

// Offer what the server listed as choices for a default (calendar, task list).
function fillPicker(id, items, blank) {
  const picker = $(id);
  if (!picker || !(items || []).length) return;
  picker.innerHTML = '';
  const empty = document.createElement('option');
  empty.value = ''; empty.textContent = blank;
  picker.appendChild(empty);
  for (const item of items) {
    const option = document.createElement('option');
    option.value = item.name;
    option.textContent = item.name + (item.read_only ? ' (read-only on the server)' : '');
    picker.appendChild(option);
  }
  picker.hidden = false;
  const wrapper = $(id + '_label');
  if (wrapper) wrapper.hidden = false;
}

async function testCalendar(button) {
  const restore = busy(button, 'Testing');
  setStatus('probe', 'Connecting to the CalDAV server...', 'busy');
  try {
    const payload = fields(CALENDAR_FIELDS);
    const link = $('password_from');
    payload.password_from = link && link.checked ? link.value : '';
    const result = await postJSON('/test-calendar', payload);
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
    if (result.ok) {
      fillPicker('default_calendar_pick', result.calendars, '(first calendar)');
      fillPicker('default_task_list_pick', result.task_lists, '(first task list)');
    }
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

const CONTACTS_FIELDS = ['address', 'secret', 'url', 'username', 'connection_id', 'contacts_id'];

async function testContacts(button) {
  const restore = busy(button, 'Testing');
  setStatus('probe', 'Connecting to the CardDAV server...', 'busy');
  try {
    const payload = fields(CONTACTS_FIELDS);
    const link = $('password_from');
    payload.password_from = link && link.checked ? link.value : '';
    const result = await postJSON('/test-contacts', payload);
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

// --- copy ------------------------------------------------------------------
async function copyValue(button) {
  const source = $(button.dataset.copy);
  if (!source) return;
  const text = source.textContent.trim();
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement('textarea');
      area.value = text; area.setAttribute('readonly', '');
      area.style.position = 'absolute'; area.style.left = '-9999px';
      document.body.appendChild(area); area.select();
      document.execCommand('copy'); document.body.removeChild(area);
    }
    setStatus('copy-status', 'Copied.', 'ok');
  } catch (error) {
    setStatus('copy-status', 'Could not copy. Select the text and copy it by hand.', 'error');
  }
}

// --- timestamps ------------------------------------------------------------
// data-ts-part asks for one piece of the moment (the postmark prints the day,
// the month and the time on separate lines); without it, the full date and time.
function localiseTimestamps() {
  for (const cell of document.querySelectorAll('[data-ts]')) {
    const ms = Number(cell.getAttribute('data-ts')) * 1000;
    if (Number.isNaN(ms)) continue;
    const moment = new Date(ms);
    const part = cell.getAttribute('data-ts-part');
    if (part === 'day') {
      cell.textContent = String(moment.getDate()).padStart(2, '0');
    } else if (part === 'month') {
      cell.textContent = moment.toLocaleDateString(undefined, { month: 'short', year: 'numeric' });
    } else if (part === 'time') {
      cell.textContent = moment.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    } else {
      cell.textContent = moment.toLocaleString();
    }
  }
}

// The activity register, one day at a time: a heading row for each day, in
// the reader's own time zone, and the time alone on each call. Without
// scripting every row keeps its full date.
function groupByDay() {
  for (const table of document.querySelectorAll('table.logs')) {
    const body = table.tBodies[0];
    if (!body || table.tBodies.length > 1) continue;
    const columns = table.tHead ? table.tHead.rows[0].cells.length : 1;
    let group = null;
    let last = '';
    for (const row of Array.from(body.rows)) {
      const cell = row.querySelector('[data-ts]');
      const ms = cell ? Number(cell.getAttribute('data-ts')) * 1000 : NaN;
      if (Number.isNaN(ms)) continue;
      const moment = new Date(ms);
      const day = moment.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
      if (day !== last) {
        group = document.createElement('tbody');
        const head = document.createElement('tr');
        head.className = 'day';
        const th = document.createElement('th');
        th.colSpan = columns;
        th.scope = 'rowgroup';
        th.textContent = day;
        head.appendChild(th);
        group.appendChild(head);
        table.insertBefore(group, body);
        last = day;
      }
      cell.textContent = moment.toLocaleTimeString();
      group.appendChild(row);
    }
    if (!body.rows.length) body.remove();
  }
}

// --- wiring ----------------------------------------------------------------
const ACTIONS = {
  register: doRegister,
  login: doLogin,
  detect: detectSettings,
  'test-mailbox': testMailbox,
  'test-calendar': testCalendar,
  'test-contacts': testContacts,
  copy: copyValue,
  'reveal-secret': revealSecret,
};

document.addEventListener('click', function (event) {
  const trigger = event.target.closest('[data-action]');
  if (!trigger) return;
  const handler = ACTIONS[trigger.dataset.action];
  if (!handler) return;
  event.preventDefault();
  handler(trigger);
});

// --- mailbox form: show which settings apply --------------------------------
// Sending limits mean nothing for a mailbox the agent cannot send from, and
// attachments are read only for an indexed mailbox. The limits stay in the
// form (dimmed, still sent) so switching back does not lose them.
function onScopeChange() {
  const access = document.querySelector('input[name="access"]:checked');
  const limits = $('sending_limits');
  if (access && limits) {
    const sends = access.value === 'full';
    limits.toggleAttribute('data-inactive', !sends);
    const note = $('sending_limits_note');
    if (note) note.hidden = sends;
  }
  const index = $('index');
  for (const id of ['index_attachments_label', 'index_semantic_label']) {
    const label = $(id);
    if (index && label) label.toggleAttribute('data-inactive', !index.checked);
  }
  const files = $('index_attachments');
  const ocr = $('index_ocr_label');
  if (index && files && ocr) ocr.toggleAttribute('data-inactive', !(index.checked && files.checked));
}

// The calendar form: with a mailbox's password, the password field is not used.
function onPasswordLinkChange() {
  const link = $('password_from');
  const secret = $('secret');
  if (!link || !secret) return;
  secret.disabled = link.checked;
  secret.required = !link.checked && secret.dataset.required === '1';
  const label = $('secret_label');
  if (label) label.toggleAttribute('data-inactive', link.checked);
}

// --- long pages: mark the section on screen in the page index -----------------
// The current section is the last one whose top has passed the upper third of
// the window; at the very bottom of the page, the last one.
function watchSections() {
  const links = Array.from(document.querySelectorAll('.jump a[href^="#"]'));
  const pairs = links
    .map(function (link) { return [link, document.getElementById(link.getAttribute('href').slice(1))]; })
    .filter(function (pair) { return pair[1]; });
  if (!pairs.length) return;
  let queued = false;
  function mark() {
    queued = false;
    const line = window.innerHeight / 3;
    let current = null;
    for (const pair of pairs) {
      if (pair[1].getBoundingClientRect().top <= line) current = pair[0];
    }
    const bottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
    if (bottom) current = pairs[pairs.length - 1][0];
    for (const pair of pairs) {
      if (pair[0] === current) pair[0].setAttribute('aria-current', 'true');
      else pair[0].removeAttribute('aria-current');
    }
    // On a phone the index scrolls sideways: keep the marked link in view.
    const bar = current && current.parentElement;
    if (bar && bar.scrollWidth > bar.clientWidth) {
      bar.scrollLeft = Math.max(0, current.offsetLeft - (bar.clientWidth - current.offsetWidth) / 2);
    }
  }
  function queue() {
    if (queued) return;
    queued = true;
    window.requestAnimationFrame(mark);
  }
  window.addEventListener('scroll', queue, { passive: true });
  window.addEventListener('resize', queue);
  mark();
}

document.addEventListener('change', function (event) {
  if (event.target.id === 'auth') onAuthChange();
  if (event.target.name === 'access' || event.target.id === 'index'
      || event.target.id === 'index_attachments') onScopeChange();
  if (event.target.id === 'password_from') onPasswordLinkChange();
  if (event.target.id === 'default_calendar_pick' || event.target.id === 'default_task_list_pick') {
    const target = $(event.target.id.replace(/_pick$/, ''));
    if (target) target.value = event.target.value;
  }
  // Typing a date on the activity page means "these dates", not the preset.
  if (event.target.id === 'f_since' || event.target.id === 'f_until') {
    const period = $('f_period');
    if (period) period.value = 'custom';
  }
});

document.addEventListener('submit', function (event) {
  const form = event.target;
  const submit = form.querySelector('[data-busy]');
  if (submit && !submit.disabled) busy(submit, submit.dataset.busy);
});

// --- admin: reload once the message counts are in -------------------------
function pollCounts() {
  const node = document.querySelector('[data-poll]');
  if (!node) return;
  const url = node.getAttribute('data-poll');
  let tries = 0;
  async function check() {
    tries += 1;
    try {
      const response = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      const payload = await response.json();
      if (response.ok && payload.pending === 0) { window.location.reload(); return; }
    } catch (error) { /* the next try may get through */ }
    if (tries < 80) setTimeout(check, 3000);
  }
  setTimeout(check, 3000);
}

// --- admin: the index sections follow the reading -------------------------
function followIndexes() {
  if (!document.querySelector('[data-refresh]')) return;
  async function update() {
    const current = document.querySelector('[data-refresh]');
    if (!current) return;
    try {
      const response = await fetch(current.getAttribute('data-refresh'), {
        credentials: 'same-origin', headers: { Accept: 'text/html' },
      });
      if (response.ok) {
        const holder = document.createElement('div');
        holder.innerHTML = await response.text();
        const fresh = holder.firstElementChild;
        if (fresh) {
          current.replaceWith(fresh);
          localiseTimestamps();
          if (!fresh.hasAttribute('data-refresh')) return;  // done reading
        }
      }
    } catch (error) { /* the next try may get through */ }
    setTimeout(update, 10000);
  }
  setTimeout(update, 10000);
}

document.addEventListener('DOMContentLoaded', function () {
  localiseTimestamps();
  groupByDay();
  pollCounts();
  followIndexes();
  onAuthChange();
  onScopeChange();
  onPasswordLinkChange();
  watchSections();
  // These panels render visible so the form still works without scripting;
  // hide them only once we know scripting is available to bring them back.
  for (const id of ['oauth_fields', 'default_calendar_pick_label', 'default_task_list_pick_label']) {
    const node = $(id);
    if (node && node.dataset.jsHidden === '1') node.hidden = true;
  }
});
"""


def _size_classes() -> str:
    """``v0``-``v100`` and ``w0``-``w100``: height and width in whole percent.

    Generated rather than written out: a chart has to express a magnitude, and
    with `style-src 'self'` an inline ``style`` attribute is not available.
    """
    heights = "".join(f".v{n}{{height:{n}%}}" for n in range(101))
    widths = "".join(f".w{n}{{width:{n}%}}" for n in range(101))
    return f"\n/* generated magnitude classes */\n{heights}\n{widths}\n"


APP_CSS += _size_classes()


def _fingerprint(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Typefaces
# ---------------------------------------------------------------------------

FONT_DIR = Path(__file__).with_name("fonts")

# Served by name from /assets/fonts/; anything not in this table is a 404.
FONTS: dict[str, bytes] = {
    path.name: path.read_bytes() for path in sorted(FONT_DIR.glob("*.woff2"))
}
FONT_VERSIONS = {name: _fingerprint(data) for name, data in FONTS.items()}

# The subsets Fontsource cuts these variable fonts into: Latin, then the rest
# of Latin Extended, so a page in English or French loads one file per face.
_LATIN = (
    "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,"
    "U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,"
    "U+FEFF,U+FFFD"
)
_LATIN_EXT = (
    "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,"
    "U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,"
    "U+2113,U+2C60-2C7F,U+A720-A7FF"
)


def _font_faces() -> str:
    faces = []
    for family, stem in (
        ("Atkinson Hyperlegible Next", "atkinson-hyperlegible-next"),
        ("Atkinson Hyperlegible Mono", "atkinson-hyperlegible-mono"),
    ):
        for subset, ranges in (("latin-ext", _LATIN_EXT), ("latin", _LATIN)):
            name = f"{stem}-{subset}-wght-normal.woff2"
            if name not in FONTS:
                continue  # the system fallback in --font / --mono takes over
            faces.append(
                f'@font-face {{ font-family: "{family}"; font-style: normal; '
                f"font-weight: 200 800; font-display: swap; "
                f'src: url("/assets/fonts/{name}?v={FONT_VERSIONS[name]}") format("woff2"); '
                f"unicode-range: {ranges}; }}"
            )
    return "/* typefaces */\n" + "\n".join(faces) + "\n"


APP_CSS = _font_faces() + APP_CSS

CSS_VERSION = _fingerprint(APP_CSS)
JS_VERSION = _fingerprint(APP_JS)
