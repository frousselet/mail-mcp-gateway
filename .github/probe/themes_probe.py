"""Temporary probe: the themes cloud of a made-up mailbox, with the real model.

Run inside the published image, with the branch's themes.py mounted beside
this file. Prints each theme, its size and the topics it holds, and the
share of the messages in a theme mostly of their own topic.
"""

import importlib.util
import random
import sys
import time
from collections import Counter

import numpy as np

from mail_mcp.semantic import (
    PASSAGE_TOKENS,
    ModelInfo,
    encode,
    open_model,
    passage_text,
    quantize,
)

spec = importlib.util.spec_from_file_location("themes", "/probe/themes.py")
themes = importlib.util.module_from_spec(spec)
sys.modules["themes"] = themes  # dataclasses look the module up while it loads
spec.loader.exec_module(themes)

rng = random.Random(7)
MONTHS = ["septembre", "octobre", "novembre", "décembre"]
PEOPLE = ["Claire", "Julien", "Sophie", "Marc", "Léa", "Thomas"]
TOPICS = {
    "energy": [
        ("Votre facture EDF de {m} est disponible", "Le montant de {n},{c} € sera prélevé le 15 {m}. Consultez votre espace client."),
        ("Facture d'électricité {m}", "Votre consommation du mois : {n} kWh. Montant TTC {n},{c} €."),
        ("Engie : votre échéancier gaz", "Votre nouvel échéancier de mensualités gaz naturel est disponible."),
        ("Your electricity bill is ready", "Your bill for {m} is {n}.{c} EUR, paid by direct debit."),
        ("Relevé de compteur Linky", "Votre index de consommation électrique a été transmis."),
    ],
    "parcels": [
        ("Votre commande Amazon a été expédiée", "Colis n° {id} en cours de livraison, arrivée prévue jeudi."),
        ("Colissimo : votre colis arrive demain", "Le colis {id} sera livré demain entre 9h et 13h."),
        ("Your order has shipped", "Order #{id} is on its way. Track your package."),
        ("Chronopost : livraison de votre colis", "Votre colis {id} est en point relais."),
        ("Votre commande Fnac est prête", "Retirez votre commande n° {id} en magasin."),
    ],
    "travel": [
        ("Confirmation de réservation : vol Paris - Lisbonne", "Vol AF{id}, départ {n}h{c}, enregistrement en ligne ouvert."),
        ("Your boarding pass", "Flight AF{id} to London, gate opens at {n}:{c}."),
        ("SNCF : votre e-billet TGV", "Train {id} Paris - Lyon, voiture {n}, place {c}."),
        ("Booking.com : réservation confirmée", "Hôtel à Porto, 2 nuits, arrivée le {n} {m}."),
        ("Votre vol a été retardé", "Le vol AF{id} partira avec {n} minutes de retard."),
    ],
    "condo": [
        ("Convocation à l'assemblée générale de copropriété", "L'AG se tiendra le {n} {m}. Ordre du jour : travaux de ravalement."),
        ("Syndic : appel de fonds trimestriel", "Montant de l'appel de fonds : {n}{c} €."),
        ("Copropriété : intervention dans le hall", "Un plombier interviendra mardi dans les parties communes."),
        ("Procès-verbal de l'AG", "Veuillez trouver ci-joint le procès-verbal de l'assemblée générale."),
        ("Travaux de l'ascenseur", "L'ascenseur sera à l'arrêt du {n} au {c} {m}."),
    ],
    "bank": [
        ("Votre relevé de compte de {m}", "Votre relevé mensuel est disponible dans votre espace."),
        ("Virement reçu", "Un virement de {n}{c} € a été crédité sur votre compte."),
        ("Alerte : paiement par carte", "Paiement de {n},{c} € chez un commerçant en ligne."),
        ("Boursorama : votre nouvelle carte", "Votre carte bancaire a été expédiée."),
        ("Your account statement", "Your statement for {m} is now available."),
    ],
    "health": [
        ("Doctolib : rappel de rendez-vous", "Rendez-vous avec le Dr {p} le {n} {m} à {c}h."),
        ("Confirmation de votre rendez-vous", "Votre consultation chez le dentiste est confirmée."),
        ("Ameli : remboursement effectué", "Un remboursement de {n},{c} € a été effectué."),
        ("Résultats de vos analyses", "Vos résultats d'analyses de sang sont disponibles."),
        ("Mutuelle : décompte de remboursement", "Votre complémentaire santé a remboursé {n} €."),
    ],
    "work": [
        ("Réunion d'équipe lundi", "Ordre du jour : point projet et planning du sprint {n}."),
        ("Compte rendu du comité de pilotage", "Voici le compte rendu et les actions décidées."),
        ("Invitation : revue de projet", "{p} vous invite à la revue de projet jeudi à {n}h."),
        ("Planning des congés", "Merci de saisir vos congés de fin d'année avant le {n}."),
        ("Weekly sync notes", "Notes from today's sync: roadmap, hiring, budget."),
    ],
    "newsletters": [
        ("Les nouveautés de la semaine en IA", "Cette semaine : nouveaux modèles, open source et agents."),
        ("This week in Python", "PEP updates, new releases and tutorials."),
        ("La lettre tech du vendredi", "Cloud, cybersécurité et développement web."),
        ("Hacker Newsletter #{id}", "The best links of the week about programming."),
        ("Le récap hebdo du développeur", "Frameworks JavaScript, Rust et bases de données."),
    ],
    "family": [
        ("Anniversaire de {p} samedi", "On se retrouve samedi à {n}h chez {p}, apporte le gâteau !"),
        ("Photos des vacances", "Voici les photos de la plage, à bientôt !"),
        ("Repas de Noël", "Qui apporte quoi pour le repas du 25 ? Je m'occupe du dessert."),
        ("Week-end chez les parents", "On arrive vendredi soir vers {n}h."),
        ("Nouvelles de {p}", "Tout va bien ici, on pense à vous."),
    ],
}

now = time.time()
messages = []
for topic, templates in TOPICS.items():
    for i in range(45):
        subject, body = templates[i % len(templates)]
        fill = {
            "m": rng.choice(MONTHS), "n": rng.randint(10, 99), "c": rng.randint(10, 99),
            "id": rng.randint(1000, 9999), "p": rng.choice(PEOPLE),
        }
        date = now - rng.randint(0, 3 * 365 * 86400)
        messages.append((date, subject.format(**fill), body.format(**fill), topic, i % len(templates)))
messages.sort()


info = ModelInfo.load("/opt/mail-mcp/model")
session, tokenizer = open_model(info, 2)
began = time.time()
texts = [info.passage_prefix + passage_text(m[1], m[2]) for m in messages]
vectors = quantize(encode(session, tokenizer, info, texts, PASSAGE_TOKENS))
print(f"{len(texts)} messages encoded in {time.time() - began:.1f} s")
matrix = np.frombuffer(b"".join(vectors), dtype=np.int8).reshape(len(vectors), -1)
topics = np.array([m[3] for m in messages])

captured = {}
original = themes._Words.labels


def spy(self, assigned, k):
    labels = original(self, assigned, k)
    captured["assigned"], captured["labels"] = assigned.copy(), labels
    return labels


themes._Words.labels = spy


def run(title):
    began = time.time()
    found = themes.find_themes(
        [m[0] for m in messages], [m[1] for m in messages], matrix, now=now
    )
    seconds = time.time() - began
    assigned, labels = captured["assigned"], captured["labels"]
    named = np.array([
        " · ".join(sorted((labels[a] or "Other").split(" · "))) for a in assigned
    ])
    total = 0
    for name in set(named.tolist()):
        total += Counter(topics[named == name].tolist()).most_common(1)[0][1]
    print(f"{title}: {len(found.labels)} themes, purity {total / len(named):.3f}, "
          f"{seconds:.2f} s, sum {sum(found.counts)} of {found.messages}")
    for label, count in zip(found.labels, found.counts, strict=True):
        key = " · ".join(sorted(label.split(" · ")))
        held = Counter(topics[named == key].tolist())
        print(f"    {label}: {count} {dict(held.most_common())}")


run("cloud (60 groups at most, two thirds kept, 40 at most, 2 words)")
themes.SAMPLE = 150
run("same, groups made on 150 messages only")
themes.SAMPLE = 6000
themes.LABEL_WORDS = 3
run("same, 3 words")
sys.exit(0)
