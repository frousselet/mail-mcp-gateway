"""Temporary probe: theme names given by a small local language model.

Run in python:3.12-slim with llama-cpp-python built for AVX, FMA and F16C
without AVX2 (the A10-7850K's set). For each model: its file, licence, load
time, and for each made-up group of mail the name it gives, with the list of
themes offered and without, and the time each name took.
"""

import os
import random
import sys
import time

from huggingface_hub import HfApi, hf_hub_download
from llama_cpp import Llama

sys.path.insert(0, os.path.dirname(__file__))
from mail_samples import THEMES, TOPICS  # noqa: E402

THREADS = int(os.environ.get("THREADS", "2"))
CANDIDATES = [
    "unsloth/Qwen3.5-0.8B-GGUF",
    "unsloth/Qwen3.5-2B-GGUF",
    "unsloth/Qwen3-1.7B-GGUF",
    "unsloth/Ministral-3-3B-Instruct-2512-GGUF",
]
rng = random.Random(5)
MONTHS = ["septembre", "octobre", "novembre", "décembre"]
PEOPLE = ["Claire", "Julien", "Sophie", "Marc", "Léa", "Thomas"]


def sample(templates, count=12):
    rows = []
    for i in range(count):
        subject, body = templates[i % len(templates)]
        fill = {"m": rng.choice(MONTHS), "n": rng.randint(10, 99), "c": rng.randint(10, 99),
                "id": rng.randint(1000, 9999), "p": rng.choice(PEOPLE)}
        rows.append(f"- {subject.format(**fill)} : {body.format(**fill)[:80]}")
    return "\n".join(rows)


GROUPS = {topic: (expected, sample(templates)) for topic, (expected, templates) in TOPICS.items()}
LISTED = ", ".join(THEMES)


def question(lines, offer):
    text = (
        "Voici des messages d'un même groupe d'une boîte mail (sujet : début du texte).\n"
        f"{lines}\n\n"
        "Donne le thème de ce groupe : un nom court de 1 à 3 mots, en français, comme "
        "le nom d'un dossier de classement."
    )
    if offer:
        text += f" Si l'un de ces thèmes convient, reprends-le tel quel : {LISTED}."
    return text + " Réponds seulement par le nom."


def pick(api, repo):
    try:
        files = api.list_repo_files(repo)
    except Exception as e:
        print(f"{repo}: not found ({type(e).__name__})")
        return None, None
    ggufs = [f for f in files if f.endswith(".gguf") and "mmproj" not in f.lower()]
    for wanted in ("Q4_K_M", "Q4_K_XL", "Q5_K_M", "Q8_0"):
        chosen = [f for f in ggufs if wanted in f and "UD-" not in f] or [f for f in ggufs if wanted in f]
        if chosen:
            return chosen[0], files
    print(f"{repo}: no usable file in {ggufs[:10]}")
    return None, None


def answer(llm, repo, text):
    if "Qwen" in repo:
        # ChatML, thinking switched off by an empty thinking block.
        prompt = (f"<|im_start|>user\n{text}<|im_end|>\n"
                  "<|im_start|>assistant\n<think>\n\n</think>\n\n")
        out = llm(prompt, max_tokens=16, temperature=0, stop=["\n", "<|im_end|>"])
        return out["choices"][0]["text"].strip(), out["usage"]
    out = llm.create_chat_completion(
        messages=[{"role": "user", "content": text}], max_tokens=16, temperature=0
    )
    return out["choices"][0]["message"]["content"].strip().splitlines()[0], out["usage"]


api = HfApi()
for repo in CANDIDATES:
    filename, _ = pick(api, repo)
    if filename is None:
        continue
    try:
        info = api.model_info(repo)
        licence = (info.card_data or {}).get("license") if info.card_data else None
        base = (info.card_data or {}).get("base_model") if info.card_data else None
    except Exception:
        licence = base = None
    began = time.time()
    path = hf_hub_download(repo, filename)
    size = os.path.getsize(path)
    print(f"\n=== {repo} {filename}: {size / 1e9:.2f} GB, licence {licence}, base {base}, "
          f"downloaded in {time.time() - began:.0f} s")
    began = time.time()
    try:
        llm = Llama(model_path=path, n_ctx=2048, n_threads=THREADS, n_batch=256, verbose=False)
    except Exception as e:
        print(f"  cannot load: {e}")
        continue
    print(f"  loaded in {time.time() - began:.1f} s, {THREADS} threads")
    for offer in (True, False):
        right = 0
        spent = 0.0
        tokens = 0
        print(f"  -- {'with the list offered' if offer else 'free names'}")
        for topic, (expected, lines) in GROUPS.items():
            began = time.time()
            name, usage = answer(llm, repo, question(lines, offer))
            seconds = time.time() - began
            spent += seconds
            tokens += usage["prompt_tokens"]
            right += expected is not None and name.strip(" .«»\"'").lower() == expected.lower()
            print(f"    {topic:12} expected {expected!s:26} got {name!r:40} {seconds:5.1f} s "
                  f"({usage['prompt_tokens']} tokens in)")
        listed = sum(1 for e, _ in GROUPS.values() if e is not None)
        print(f"  {right}/{listed} exactly the expected theme; {spent:.1f} s for "
              f"{len(GROUPS)} groups, {tokens / spent:.0f} prompt tokens/s overall")
    del llm
