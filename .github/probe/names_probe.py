"""Temporary probe: readable themes from a list, with the real model.

Each made-up message goes to the listed theme whose description is closest
by meaning, or to Other below a threshold. Prints how often the theme is the
expected one, for a few ways of describing the themes.
"""

import random
import time
from collections import Counter

import numpy as np

from mail_mcp.semantic import (
    PASSAGE_TOKENS,
    QUERY_TOKENS,
    ModelInfo,
    encode,
    open_model,
    passage_text,
    quantize,
)

rng = random.Random(11)
MONTHS = ["septembre", "octobre", "novembre", "décembre"]
PEOPLE = ["Claire", "Julien", "Sophie", "Marc", "Léa", "Thomas"]

# name: (French words, English words)
THEMES = {
    "Factures": ("facture, montant à payer, prélèvement, échéance, électricité, gaz, internet, téléphone",
                 "invoice, bill, amount due, payment, direct debit, utility bill"),
    "Banque": ("banque, compte bancaire, relevé de compte, virement, carte bancaire, paiement par carte",
               "bank, bank account, statement, transfer, card payment"),
    "Commandes et livraisons": ("commande, colis, expédition, livraison, suivi de colis, point relais",
                                "order, shipped, parcel, package, delivery, tracking"),
    "Voyages": ("voyage, vol, avion, train, hôtel, réservation, carte d'embarquement, billet",
                "travel, flight, train, hotel booking, boarding pass, trip"),
    "Santé": ("santé, médecin, rendez-vous médical, dentiste, analyses, mutuelle, remboursement de soins",
              "health, doctor, medical appointment, dentist, lab results"),
    "Logement": ("logement, copropriété, syndic, loyer, travaux, assemblée générale, immeuble",
                 "housing, rent, landlord, building, homeowners association"),
    "Travail": ("travail, réunion, projet, compte rendu, planning, équipe, collègues",
                "work, meeting, project, team, minutes, schedule"),
    "Développement": ("développement logiciel, code, dépôt, pull request, ticket, build, déploiement",
                      "software development, code, repository, GitHub, pull request, issue, CI build"),
    "Serveurs": ("serveur, supervision, sauvegarde, alerte, disque, service arrêté, certificat",
                 "server, monitoring, backup report, alert, disk, service down, certificate"),
    "Lettres d'information": ("lettre d'information, newsletter, actualités de la semaine, sélection d'articles",
                              "newsletter, weekly digest, news, articles, roundup"),
    "Promotions": ("promotion, offre, réduction, soldes, code promo, bon plan",
                   "sale, discount, deal, offer, promo code"),
    "Sécurité des comptes": ("sécurité, connexion, mot de passe, code de vérification, nouvel appareil",
                             "security alert, sign-in, password reset, verification code, new device"),
    "Comptes et inscriptions": ("bienvenue, création de compte, confirmez votre adresse, inscription",
                                "welcome, account created, confirm your email, sign up"),
    "Réseaux sociaux": ("réseau social, notification, nouvel abonné, message privé, mention",
                        "social network, notification, new follower, mention, connection request"),
    "Famille et amis": ("famille, amis, anniversaire, repas, photos, vacances, nouvelles",
                        "family, friends, birthday, dinner, photos, holidays"),
    "Administratif": ("administration, impôts, déclaration, CAF, préfecture, démarche, attestation",
                      "tax, government, administration, official form"),
    "Erreurs d'envoi": ("message non distribué, adresse refusée, échec de remise du courrier",
                        "undelivered mail, delivery failure, mailer-daemon, returned to sender"),
    "Assurances": ("assurance, contrat, sinistre, attestation d'assurance, échéance",
                   "insurance, policy, claim, coverage"),
    "Événements": ("événement, invitation, inscription, billet, concert, conférence, spectacle",
                   "event, invitation, registration, ticket, concert, conference"),
    "Abonnements": ("abonnement, renouvellement, essai gratuit, résiliation, forfait",
                    "subscription, renewal, free trial, plan, cancel"),
}

# topic: (expected theme or None, [(subject, body)])
TOPICS = {
    "energy": ("Factures", [
        ("Votre facture EDF de {m} est disponible", "Le montant de {n},{c} € sera prélevé le 15 {m}."),
        ("Facture d'électricité {m}", "Votre consommation du mois : {n} kWh. Montant TTC {n},{c} €."),
        ("Free : votre facture Freebox", "Votre facture de {m} d'un montant de {n},{c} € est disponible."),
        ("Your Netflix invoice", "Amount charged: {n}.{c} EUR. Thanks for being a member."),
        ("Facture n° {id}", "Veuillez trouver ci-joint la facture n° {id} à régler sous 30 jours."),
    ]),
    "parcels": ("Commandes et livraisons", [
        ("Votre commande Amazon a été expédiée", "Colis n° {id} en cours de livraison, arrivée prévue jeudi."),
        ("Colissimo : votre colis arrive demain", "Le colis {id} sera livré demain entre 9h et 13h."),
        ("Your order has shipped", "Order #{id} is on its way. Track your package."),
        ("Confirmation de commande n° {id}", "Merci pour votre commande. Récapitulatif : {n} articles."),
        ("Votre colis est en point relais", "Retirez votre colis {id} avant le {n} {m}."),
    ]),
    "travel": ("Voyages", [
        ("Confirmation de réservation : vol Paris - Lisbonne", "Vol AF{id}, départ {n}h{c}, enregistrement en ligne ouvert."),
        ("Your boarding pass", "Flight AF{id} to London, gate opens at {n}:{c}."),
        ("SNCF : votre e-billet TGV", "Train {id} Paris - Lyon, voiture {n}, place {c}."),
        ("Booking.com : réservation confirmée", "Hôtel à Porto, 2 nuits, arrivée le {n} {m}."),
        ("Votre vol a été retardé", "Le vol AF{id} partira avec {n} minutes de retard."),
    ]),
    "condo": ("Logement", [
        ("Convocation à l'assemblée générale de copropriété", "L'AG se tiendra le {n} {m}. Ordre du jour : ravalement."),
        ("Syndic : appel de fonds trimestriel", "Montant de l'appel de fonds : {n}{c} €."),
        ("Avis d'échéance de loyer", "Votre loyer de {m} s'élève à {n}{c} €."),
        ("Travaux de l'ascenseur", "L'ascenseur sera à l'arrêt du {n} au {c} {m}."),
    ]),
    "bank": ("Banque", [
        ("Votre relevé de compte de {m}", "Votre relevé mensuel est disponible dans votre espace."),
        ("Virement reçu", "Un virement de {n}{c} € a été crédité sur votre compte."),
        ("Alerte : paiement par carte", "Paiement de {n},{c} € chez un commerçant en ligne."),
        ("Your account statement", "Your statement for {m} is now available."),
    ]),
    "health": ("Santé", [
        ("Doctolib : rappel de rendez-vous", "Rendez-vous avec le Dr {p} le {n} {m} à {c}h."),
        ("Ameli : remboursement effectué", "Un remboursement de {n},{c} € a été effectué."),
        ("Résultats de vos analyses", "Vos résultats d'analyses de sang sont disponibles."),
        ("Mutuelle : décompte de remboursement", "Votre complémentaire santé a remboursé {n} €."),
    ]),
    "work": ("Travail", [
        ("Réunion d'équipe lundi", "Ordre du jour : point projet et planning du sprint {n}."),
        ("Compte rendu du comité de pilotage", "Voici le compte rendu et les actions décidées."),
        ("Invitation : revue de projet", "{p} vous invite à la revue de projet jeudi à {n}h."),
        ("Weekly sync notes", "Notes from today's sync: roadmap, hiring, budget."),
    ]),
    "github": ("Développement", [
        ("[frousselet/agentiik] Fix the parser (PR #{n})", "@{p} requested your review on this pull request."),
        ("Re: [frousselet/agentiik] Crash on start (Issue #{n})", "I can reproduce it with the latest release."),
        ("[frousselet/mail-mcp-gateway] Run failed: tests - main ({id})", "The tests job failed on main."),
        ("[GitHub] A new release is available", "Version 1.{n}.{c} was published in the repository."),
        ("Dependabot: bump requests from 2.{n} to 2.{c}", "Bumps requests. Release notes and commits."),
    ]),
    "bounces": ("Erreurs d'envoi", [
        ("Undelivered Mail Returned to Sender", "This is the mail system. Your message could not be delivered: recipient address rejected."),
        ("Mail delivery failed: returning message to sender", "A message that you sent could not be delivered. 550 refused."),
        ("Delivery Status Notification (Failure)", "Address not found. The email account does not exist."),
        ("Message refusé : {id}", "Le serveur du destinataire a refusé votre message (daemon)."),
    ]),
    "security": ("Sécurité des comptes", [
        ("Nouvelle connexion à votre compte", "Une connexion depuis un nouvel appareil a été détectée."),
        ("Your verification code is {id}", "Use this code to sign in. It expires in 10 minutes."),
        ("Security alert: new sign-in on Windows", "We noticed a new sign-in to your account."),
        ("Réinitialisation de votre mot de passe", "Cliquez sur le lien pour choisir un nouveau mot de passe."),
    ]),
    "promo": ("Promotions", [
        ("-{n} % sur toute la boutique ce week-end", "Profitez de nos soldes avec le code PROMO{n}."),
        ("Black Friday: up to {n}% off", "Our biggest sale of the year starts now."),
        ("Offre spéciale pour vous", "Un bon de réduction de {n} € vous attend en magasin."),
        ("Dernier jour pour profiter de l'offre", "Livraison offerte jusqu'à minuit."),
    ]),
    "servers": ("Serveurs", [
        ("[Backrest] Backup succeeded: data to OVH S3", "Snapshot {id} saved, {n} files changed."),
        ("Cron <root@lab> /usr/local/bin/backup.sh", "rsync: {n} files transferred."),
        ("[UptimeRobot] Monitor is DOWN: rss.rslt.fr", "The monitor is currently down (Connection timeout)."),
        ("Your certificate for rslt.fr expires soon", "The certificate will expire in {n} days."),
    ]),
    "newsletters": ("Lettres d'information", [
        ("Les nouveautés de la semaine en IA", "Cette semaine : nouveaux modèles, open source et agents."),
        ("This week in Python", "PEP updates, new releases and tutorials."),
        ("La lettre tech du vendredi", "Cloud, cybersécurité et développement web."),
        ("Hacker Newsletter #{id}", "The best links of the week about programming."),
    ]),
    "social": ("Réseaux sociaux", [
        ("{p} wants to connect on LinkedIn", "Accept the invitation to grow your network."),
        ("Vous avez {n} nouvelles notifications", "{p} a aimé votre publication."),
        ("New follower on Mastodon", "{p} followed you."),
        ("{p} vous a mentionné dans un commentaire", "Répondez directement sur le réseau."),
    ]),
    "family": ("Famille et amis", [
        ("Anniversaire de {p} samedi", "On se retrouve samedi à {n}h chez {p}, apporte le gâteau !"),
        ("Photos des vacances", "Voici les photos de la plage, à bientôt !"),
        ("Repas de Noël", "Qui apporte quoi pour le repas du 25 ? Je m'occupe du dessert."),
        ("Nouvelles de {p}", "Tout va bien ici, on pense à vous."),
    ]),
    "admin": ("Administratif", [
        ("impots.gouv.fr : votre avis d'impôt est disponible", "Votre avis d'impôt sur le revenu est disponible."),
        ("CAF : un nouveau document est disponible", "Connectez-vous à votre espace pour le consulter."),
        ("Votre demande de passeport", "Votre titre est disponible en mairie."),
    ]),
    "signup": ("Comptes et inscriptions", [
        ("Bienvenue sur Notion", "Votre compte a bien été créé."),
        ("Confirm your email address", "Please click the link to verify your address."),
        ("Welcome to Hugging Face", "Thanks for signing up."),
    ]),
    # Nothing in the list fits these: they should go to Other.
    "hiking": (None, [
        ("Club de randonnée : sortie de dimanche", "Départ 8h, 18 km dans le Vercors, prévoir le pique-nique."),
        ("Recette du gratin dauphinois", "Pommes de terre, crème, ail, muscade. Cuisson 1h."),
        ("Partie d'échecs de mardi", "Rendez-vous au club à 20h pour le tournoi rapide."),
        ("Le potager en novembre", "Pensez à pailler les plantations avant les gelées."),
    ]),
}

messages = []
for topic, (expected, templates) in TOPICS.items():
    for i in range(30):
        subject, body = templates[i % len(templates)]
        fill = {
            "m": rng.choice(MONTHS), "n": rng.randint(10, 99), "c": rng.randint(10, 99),
            "id": rng.randint(1000, 9999), "p": rng.choice(PEOPLE),
        }
        messages.append((subject.format(**fill), body.format(**fill), topic, expected))

info = ModelInfo.load("/opt/mail-mcp/model")
session, tokenizer = open_model(info, 2)
began = time.time()
passages = [info.passage_prefix + passage_text(m[0], m[1]) for m in messages]
stored = quantize(encode(session, tokenizer, info, passages, PASSAGE_TOKENS))
matrix = np.frombuffer(b"".join(stored), dtype=np.int8).reshape(len(stored), -1).astype(np.float32)
matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
print(f"{len(messages)} messages encoded in {time.time() - began:.1f} s")

names = list(THEMES)
expected = [m[3] for m in messages]
topics = [m[2] for m in messages]


def unit(rows):
    rows = np.asarray(rows, dtype=np.float32)
    return rows / np.linalg.norm(rows, axis=-1, keepdims=True)


def texts_vectors(texts, prefix, tokens=QUERY_TOKENS):
    return encode(session, tokenizer, info, [prefix + t for t in texts], tokens)


def one_text(prefix):
    return texts_vectors(
        [f"{n} : {fr}. {en}" for n, (fr, en) in THEMES.items()], prefix
    )


def averaged(prefix):
    rows = []
    for name, (fr, en) in THEMES.items():
        parts = [name, fr, en]
        rows.append(texts_vectors(parts, prefix).mean(axis=0))
    return unit(rows)


def report(title, labels, messages_matrix=None):
    m = matrix if messages_matrix is None else messages_matrix
    scores = m @ labels.T
    order = np.argsort(-scores, axis=1)
    best = scores[np.arange(len(m)), order[:, 0]]
    second = scores[np.arange(len(m)), order[:, 1]]
    chosen = [names[i] for i in order[:, 0]]
    listed = [i for i, e in enumerate(expected) if e is not None]
    others = [i for i, e in enumerate(expected) if e is None]
    top1 = sum(chosen[i] == expected[i] for i in listed) / len(listed)
    # The threshold that sorts best: right theme kept, unlisted sent to Other.
    results = []
    for t in np.unique(np.round(best, 3)):
        right = sum(chosen[i] == expected[i] and best[i] >= t for i in listed)
        rejected = sum(best[i] < t for i in others)
        results.append(((right + rejected) / len(m), t, right / len(listed), rejected / len(others)))
    score, t, kept, rejected = max(results)
    print(f"\n{title}\n  top-1 on listed topics {top1:.3f}; best threshold {t:.3f}: "
          f"{score:.3f} of all right ({kept:.3f} of listed in their theme, "
          f"{rejected:.3f} of unlisted in Other); best score median listed "
          f"{np.median(best[listed]):.3f}, unlisted {np.median(best[others]):.3f}; "
          f"margin median {np.median((best - second)[listed]):.3f}")
    for topic in TOPICS:
        rows = [i for i, x in enumerate(topics) if x == topic]
        got = Counter(chosen[i] if best[i] >= t else "Other" for i in rows)
        print(f"    {topic} -> {TOPICS[topic][0]}: {dict(got.most_common(3))}")
    return labels, best, order


report("A: one text per theme, query prefix", one_text(info.query_prefix))
report("B: one text per theme, passage prefix", one_text(info.passage_prefix))
labels, _, _ = report("C: name, French words and English words averaged, query prefix",
                      averaged(info.query_prefix))
report("D: same, passage prefix", averaged(info.passage_prefix))

mean = matrix.mean(axis=0)
centred = unit(matrix - mean)
report("E: C, with the messages and the themes centred on the mailbox", unit(labels - mean), centred)

# F: each theme moves toward the messages it holds most clearly, twice.
moved = labels.copy()
for _ in range(2):
    scores = matrix @ moved.T
    best = scores.argmax(axis=1)
    top = scores.max(axis=1)
    rows = []
    for k in range(len(names)):
        held = (best == k) & (top >= np.quantile(top, 0.3))
        rows.append(moved[k] if not held.any() else labels[k] + matrix[held].mean(axis=0))
    moved = unit(rows)
report("F: C, each theme moved toward the messages it holds clearly (2 rounds)", moved)

began = time.time()
for _ in range(10):
    (matrix @ labels.T).argmax(axis=1)
print(f"\nscoring {len(matrix)} messages against {len(names)} themes: "
      f"{(time.time() - began) / 10 * 1000:.2f} ms")
