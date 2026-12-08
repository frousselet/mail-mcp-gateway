"""Temporary probe (removed before merge): which multilingual embedding model to ship.

  list REPO...                       revision, files, sizes and sha256
  run <dir> <pool> <prefix>          quality and speed of every .onnx file in <dir>
  same <dir> <file> <pool> <prefix> <out.npy>   embeddings of the test set
  compare <ref.npy> <other.npy>      cosine and ranking of two runs
"""

import json
import os
import sys
import time
import urllib.request

PASSAGES = [
    "Bonjour François, votre facture EDF de novembre est disponible dans votre espace client. "
    "Montant à régler : 84,20 euros, prélevé le 15 décembre. Cordialement, le service client.",
    "Bonjour à tous, l'assemblée générale annuelle de la copropriété se tiendra le 12 janvier à "
    "18 h dans la salle municipale. À l'ordre du jour : ravalement de façade et budget 2027. "
    "Merci de renvoyer votre pouvoir si vous ne pouvez pas venir. Le syndic.",
    "Hello, your Amazon order #402-1234567 has shipped and will arrive on Thursday between 9am "
    "and 1pm. Track your package in the app.",
    "Salut ! On a réservé le camion chez Leclerc location pour le 28 décembre. Il faudra être là "
    "à 8 h pour charger les cartons. Tu peux prévenir Paul ? Bises, Élise",
    "Coucou, Claire fête ses 40 ans samedi soir chez elle, à partir de 20 h. Apportez un dessert "
    "si vous pouvez ! Dis-moi si vous venez.",
    "Dear passenger, your flight AF1234 from Paris CDG to Lisbon has been delayed by 2 hours. "
    "New departure time: 16:45. We apologize for the inconvenience. Air France",
    "Votre colis Colissimo a été déposé dans votre point relais Tabac de la Gare. Vous avez 10 "
    "jours pour le retirer avec une pièce d'identité.",
    "Madame, Monsieur, votre contrat d'assurance habitation n° 55-889 arrive à échéance le 1er "
    "février. Sans résiliation de votre part, il sera reconduit automatiquement. MAIF",
    "Bonjour, suite à notre entretien de mardi, j'ai le plaisir de vous confirmer votre embauche "
    "au poste de chef de projet à compter du 3 mars. Le contrat vous sera envoyé cette semaine.",
    "Hi François, could you review the pull request before Friday? The CI is green and I fixed "
    "the comments from last week. Thanks, Marc",
    "Votre rendez-vous chez le Dr Martin, dentiste, est confirmé le lundi 15 décembre à 10 h 30. "
    "En cas d'empêchement, merci de prévenir 48 h à l'avance.",
    "La mairie vous informe que la collecte des encombrants aura lieu le 20 décembre dans votre "
    "rue. Déposez vos objets la veille au soir sur le trottoir.",
    "Bonjour, nous avons bien reçu votre déclaration de sinistre suite au dégât des eaux du 2 "
    "décembre. Un expert passera chez vous la semaine prochaine pour évaluer les dommages.",
    "Your password was changed successfully. If you did not make this change, secure your "
    "account immediately by resetting your password.",
    "Chers parents, la sortie scolaire au musée d'histoire naturelle aura lieu le jeudi 18. "
    "Merci de prévoir un pique-nique et de signer l'autorisation jointe.",
    "Bonjour, je vous confirme la réservation de la chambre double pour deux nuits, du 23 au 25 "
    "décembre, petit-déjeuner inclus. Hôtel du Lac, Annecy.",
    "Votre avis d'imposition 2026 est disponible dans votre espace particulier sur impots.gouv.fr. "
    "Le solde sera prélevé à partir de septembre.",
    "Hey, the band rehearsal is moved to Wednesday 7pm at the usual studio. Bring the new songs "
    "printed out. Cheers, Tom",
    "Bonjour, votre abonnement Freebox sera augmenté de 2 euros par mois à partir du 1er janvier. "
    "Vous pouvez résilier sans frais pendant quatre mois.",
    "Merci pour votre commande de croquettes pour chat. Elle sera livrée par Chronopost demain "
    "avant 13 h.",
]
QUERIES = [
    ("combien je dois payer pour l'électricité", 0),
    ("réunion des copropriétaires et travaux de l'immeuble", 1),
    ("quand arrive ma livraison", 2),
    ("location d'un utilitaire pour le déménagement", 3),
    ("anniversaire chez une amie", 4),
    ("mon avion a du retard", 5),
    ("paquet à récupérer chez un commerçant", 6),
    ("renouvellement de l'assurance de la maison", 7),
    ("offre d'emploi acceptée, date de début", 8),
    ("demande de relecture de code", 9),
    ("rendez-vous médical pour les dents", 10),
    ("ramassage des vieux meubles", 11),
    ("fuite d'eau et visite de l'expert", 12),
    ("security alert about my login", 13),
    ("excursion de l'école de mon enfant", 14),
    ("hotel booking for Christmas", 15),
    ("impôts sur le revenu", 16),
    ("répétition du groupe de musique", 17),
    ("hausse du prix de la box internet", 18),
    ("nourriture pour animaux", 19),
]
LONG = (
    "Bonjour, je vous écris au sujet du dossier que nous avons évoqué la semaine dernière. "
    "Comme convenu, vous trouverez ci-joint les documents demandés, ainsi que le devis révisé. "
) * 12


def api(path):
    with urllib.request.urlopen("https://huggingface.co/api/" + path, timeout=60) as r:
        return json.load(r)


def listing(repos):
    for repo in repos:
        try:
            info = api(f"models/{repo}/revision/main")
        except Exception as e:
            print(f"## {repo}: {e}")
            continue
        sha = info.get("sha")
        print(f"## {repo} sha={sha} license={info.get('cardData', {}).get('license')}")
        for path in ("", "onnx"):
            try:
                items = api(f"models/{repo}/tree/{sha}/{path}".rstrip("/"))
            except Exception as e:
                print(f"   {path or '.'}: {e}")
                continue
            for item in items:
                if item.get("type") == "file":
                    lfs = item.get("lfs") or {}
                    print(f"   {item['path']}\t{item.get('size')}\t{lfs.get('oid', '')}")


def session(path, threads=1):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    return ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])


def embed(sess, tok, texts, pool, max_len=256):
    import numpy as np

    tok.no_padding()
    tok.enable_truncation(max_len)
    names = [i.name for i in sess.get_inputs()]
    rows = []
    for text in texts:
        ids = np.array([tok.encode(text).ids], dtype=np.int64)
        feed = {}
        for name in names:
            feed[name] = ids if name == "input_ids" else (
                np.ones_like(ids) if name == "attention_mask" else np.zeros_like(ids))
        out = sess.run(None, feed)[0][0]
        rows.append(out[0] if pool == "cls" else out.mean(0))
    vec = np.stack(rows)
    return vec / np.linalg.norm(vec, axis=1, keepdims=True)


def testset(sess, tok, pool, prefix):
    import numpy as np

    q, p = ("query: ", "passage: ") if prefix == "e5" else ("", "")
    passages = embed(sess, tok, [p + t for t in PASSAGES], pool)
    queries = embed(sess, tok, [q + t for t, _ in QUERIES], pool, 64)
    return np.concatenate([passages, queries])


def score(vectors):
    import numpy as np

    passages, queries = vectors[: len(PASSAGES)], vectors[len(PASSAGES):]
    scores = queries @ passages.T
    ranks = [int((scores[i] > scores[i, want]).sum()) + 1 for i, (_, want) in enumerate(QUERIES)]
    top1 = sum(r == 1 for r in ranks)
    mrr = sum(1 / r for r in ranks) / len(ranks)
    missed = [QUERIES[i][0] for i, r in enumerate(ranks) if r > 1]
    return f"top1={top1}/{len(QUERIES)} mrr={mrr:.3f} missed={missed}"


def run(directory, pool, prefix):
    import numpy as np
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(os.path.join(directory, "tokenizer.json"))
    files = sorted(f for f in os.listdir(directory) if f.endswith(".onnx"))
    files.sort(key=lambda f: f != "model.onnx")
    reference = None
    for name in files:
        path = os.path.join(directory, name)
        try:
            sess = session(path)
        except Exception as e:
            print(f"   {name}: cannot load: {e}")
            continue
        vectors = testset(sess, tok, pool, prefix)
        np.save(os.path.join(directory, name + ".npy"), vectors)
        if name == "model.onnx":
            reference = vectors
        drift = ""
        if reference is not None:
            drift = f" cos_vs_fp32(min)={float((reference * vectors).sum(1).min()):.4f}"
        timing = []
        for threads in (1, 2):
            s = session(path, threads)
            embed(s, tok, [LONG], pool)
            started = time.perf_counter()
            embed(s, tok, [LONG] * 8, pool)
            timing.append(f"{threads}t={(time.perf_counter() - started) / 8 * 1000:.0f}ms")
        print(f"   {name}: {score(vectors)}{drift} per256tok {' '.join(timing)}")


def same(directory, name, pool, prefix, out):
    import numpy as np
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(os.path.join(directory, "tokenizer.json"))
    vectors = testset(session(os.path.join(directory, name)), tok, pool, prefix)
    np.save(out, vectors)
    print("saved", out)


def compare(reference, other):
    import numpy as np

    a, b = np.load(reference), np.load(other)
    print(f"   cos(min)={float((a * b).sum(1).min()):.4f} {score(b)}")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "list":
        listing(sys.argv[2:])
    elif command == "run":
        run(*sys.argv[2:5])
    elif command == "same":
        same(*sys.argv[2:7])
    elif command == "compare":
        compare(*sys.argv[2:4])
