"""Temporary probe (removed before merge): which multilingual embedding model to ship.

  list                       revision, files, sizes and sha256 of the candidates
  run <dir> <pool> <prefix>  quality and speed of every .onnx file in <dir>
  same <dir> <file> <pool> <prefix> <out.npy>   embeddings of the test set, for comparison
"""

import json
import sys
import time
import urllib.request

REPOS = [
    "intfloat/multilingual-e5-small",
    "Xenova/multilingual-e5-small",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "ibm-granite/granite-embedding-107m-multilingual",
]

PASSAGES = [
    "Votre facture EDF du mois de novembre est disponible dans votre espace client. Montant : 84,20 €.",
    "Rappel : réunion de copropriété le 12 janvier à 18 h, salle municipale.",
    "Your Amazon order has shipped and will arrive on Thursday.",
    "Le déménagement est prévu du 28 au 31 décembre, pensez à réserver le camion.",
    "Invitation au dîner d'anniversaire de Claire samedi soir.",
    "Your flight AF1234 from Paris to Lisbon has been delayed by 2 hours.",
    "Votre colis Colissimo a été déposé en point relais, retrait sous 10 jours.",
    "Le contrat d'assurance habitation sera renouvelé le 1er février.",
]
QUERIES = [
    ("électricité à payer", 0),
    ("assemblée générale de l'immeuble", 1),
    ("livraison de ma commande", 2),
    ("location d'un utilitaire pour le déménagement", 3),
    ("fête d'anniversaire", 4),
    ("retard d'avion", 5),
    ("parcel waiting at the pickup point", 6),
    ("home insurance renewal", 7),
]
LONG = (
    "Bonjour, je vous écris au sujet du dossier que nous avons évoqué la semaine dernière. "
    "Comme convenu, vous trouverez ci-joint les documents demandés, ainsi que le devis révisé. "
) * 12


def api(path):
    with urllib.request.urlopen("https://huggingface.co/api/" + path, timeout=60) as r:
        return json.load(r)


def listing():
    for repo in REPOS:
        try:
            info = api(f"models/{repo}/revision/main")
        except Exception as e:
            print(f"## {repo}: {e}")
            continue
        sha = info.get("sha")
        print(f"## {repo} sha={sha} license={info.get('cardData', {}).get('license')} "
              f"tags={[t for t in info.get('tags', []) if 'license' in t or t in ('onnx', 'transformers.js')]}")
        for path in ("", "onnx"):
            try:
                items = api(f"models/{repo}/tree/{sha}/{path}".rstrip("/"))
            except Exception as e:
                print(f"   {path or '.'}: {e}")
                continue
            for item in items:
                if item.get("type") != "file":
                    continue
                lfs = item.get("lfs") or {}
                print(f"   {item['path']}\t{item.get('size')}\t{lfs.get('oid', 'git:' + item.get('oid', ''))}")


def session(path, threads=1):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    return ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])


def embed(sess, tok, texts, pool, max_len=512):
    import numpy as np

    tok.enable_truncation(max_len)
    tok.enable_padding()
    enc = tok.encode_batch(texts)
    ids = np.array([e.ids for e in enc], dtype=np.int64)
    mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
    feed = {}
    for item in sess.get_inputs():
        if item.name == "input_ids":
            feed[item.name] = ids
        elif item.name == "attention_mask":
            feed[item.name] = mask
        elif item.name == "token_type_ids":
            feed[item.name] = np.zeros_like(ids)
    out = sess.run(None, feed)[0]
    if pool == "cls":
        vec = out[:, 0]
    else:
        m = mask[..., None].astype(np.float32)
        vec = (out * m).sum(1) / m.sum(1)
    return vec / np.linalg.norm(vec, axis=1, keepdims=True)


def testset(sess, tok, pool, prefix):
    q, p = ("query: ", "passage: ") if prefix == "e5" else ("", "")
    passages = embed(sess, tok, [p + t for t in PASSAGES], pool)
    queries = embed(sess, tok, [q + t for t, _ in QUERIES], pool)
    return passages, queries


def run(directory, pool, prefix):
    import os

    import numpy as np
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(os.path.join(directory, "tokenizer.json"))
    files = sorted(f for f in os.listdir(directory) if f.endswith(".onnx"))
    reference = None
    for name in files:
        path = os.path.join(directory, name)
        try:
            sess = session(path)
        except Exception as e:
            print(f"   {name}: cannot load: {e}")
            continue
        passages, queries = testset(sess, tok, pool, prefix)
        scores = queries @ passages.T
        top1 = sum(int(scores[i].argmax() == want) for i, (_, want) in enumerate(QUERIES))
        if name == "model.onnx":
            reference = (passages, queries)
        drift = ""
        if reference is not None:
            cos = float(np.mean(np.sum(reference[0] * passages, axis=1)))
            drift = f" cos_vs_fp32={cos:.4f}"
        timing = []
        for threads in (1, 2):
            s = session(path, threads)
            embed(s, tok, [LONG], pool, 256)
            started = time.perf_counter()
            embed(s, tok, [LONG] * 8, pool, 256)
            timing.append(f"{threads}t={(time.perf_counter() - started) / 8 * 1000:.0f}ms")
        print(f"   {name}: top1={top1}/{len(QUERIES)}{drift} per256tok {' '.join(timing)} "
              f"size={os.path.getsize(path) // 1_000_000}MB")


def same(directory, name, pool, prefix, out):
    import os

    import numpy as np
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(os.path.join(directory, "tokenizer.json"))
    passages, queries = testset(session(os.path.join(directory, name)), tok, pool, prefix)
    np.save(out, np.concatenate([passages, queries]))
    print("saved", out)


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "list":
        listing()
    elif command == "run":
        run(*sys.argv[2:5])
    elif command == "same":
        same(*sys.argv[2:7])
