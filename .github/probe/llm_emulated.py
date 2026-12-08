"""Temporary probe: the smallest model answers the same on this processor and
on an emulated one without AVX2 (the same build of llama.cpp, greedy)."""

import glob
import os
import sys
import time

from llama_cpp import Llama

found = sorted(glob.glob("/root/.cache/huggingface/hub/**/*.gguf", recursive=True),
               key=os.path.getsize)
if not found:
    sys.exit("no model downloaded")
path = found[0]
began = time.time()
llm = Llama(model_path=path, n_ctx=256, n_threads=2, verbose=False)
prompt = ("<|im_start|>user\nDonne le thème de ces sujets en 1 à 3 mots : Votre facture EDF ; "
          "Facture Free ; Facture n° 1234.<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
out = llm(prompt, max_tokens=6, temperature=0, stop=["\n", "<|im_end|>"])
print(f"model {os.path.basename(path)}")
print(f"answer {out['choices'][0]['text'].strip()!r}")
print(f"seconds {time.time() - began:.0f}")
