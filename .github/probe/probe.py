"""Temporary: check the search examples given in the docs with the real model."""

import numpy as np

from mail_mcp.semantic import (
    MODEL_DIR, PASSAGE_TOKENS, QUERY_TOKENS, ModelInfo, encode, open_model,
)

PASSAGES = [
    "Your flight AF1234 from Paris to Lisbon has been delayed by 2 hours. New departure 16:45.",
    "Collecte des encombrants : la mairie passera le 14 janvier dans votre rue. "
    "Sortez vos objets la veille au soir.",
    "Votre TGV INOUI 6201 Paris - Lyon est annoncé avec 30 minutes de retard.",
    "Votre facture d'électricité de novembre est disponible. Montant : 84,20 €.",
    "Rappel : assemblée générale de la copropriété le 12 janvier à 18 h.",
    "Invitation au dîner d'anniversaire de Claire samedi soir.",
    "Your order has shipped and will arrive on Thursday.",
    "Déchetterie : nouveaux horaires d'ouverture à partir du 1er janvier.",
    "IKEA : votre canapé sera livré mardi entre 8 h et 12 h.",
    "Boarding pass for your flight to Lisbon on 12 December.",
    "Rappel de rendez-vous chez le dentiste lundi à 9 h 30.",
    "Newsletter : dix recettes de saison pour l'hiver.",
    "Your package from the airport duty free is ready for pickup.",
    "Vente de meubles anciens ce week-end à la brocante du village.",
]
QUERIES = [
    ("retard d'avion", 0),
    ("ramassage des vieux meubles", 1),
    ("facture EDF à payer", 3),
    ("réunion des copropriétaires", 4),
    ("birthday party", 5),
    ("vol retardé", 0),
    ("flight delayed", 0),
    ("enlèvement des encombrants", 1),
]

info = ModelInfo.load(MODEL_DIR)
session, tokenizer = open_model(info, 2)
p = encode(session, tokenizer, info, [info.passage_prefix + t for t in PASSAGES], PASSAGE_TOKENS)
q = encode(session, tokenizer, info, [info.query_prefix + t for t, _ in QUERIES], QUERY_TOKENS)
for row, (query, want) in zip(q @ p.T, QUERIES, strict=True):
    order = [int(i) for i in np.argsort(-row)]
    print(f"{query!r}: expected passage {want} at rank {order.index(want) + 1}, "
          f"top 3 {[(i, round(float(row[i]), 3)) for i in order[:3]]}")
