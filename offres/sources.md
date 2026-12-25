# Sources testées le 2026-12-25 (client automatique : curl / urllib, User-Agent navigateur)

| Source | Lisible par un robot | API / flux | Qualité du texte | Notes |
|---|---|---|---|---|
| LinkedIn (recherche "guest" + page publique d'offre) | oui, avec limite de débit (429 fréquents, même à 12-20 s d'écart) | pas d'API publique de recherche (non vérifié aujourd'hui) | texte complet, listes conservées | métadonnées contrat peu fiables ("Temps plein" sur des alternances). Les conditions d'utilisation de LinkedIn interdisent la collecte automatisée (connaissance générale, non relue) : à éviter pour un collecteur |
| SmartRecruiters (Sopra Steria, Devoteam, Wavestone, Bosch, CERN...) | oui | oui, JSON public sans clé : api.smartrecruiters.com/v1/companies/{id}/postings[/{id}] | complet, sections structurées | il faut connaître l'identifiant de chaque entreprise |
| Greenhouse (Celonis...) | oui | oui, sans clé : boards-api.greenhouse.io/v1/boards/{id}/jobs[/{id}] | complet (HTML) | une offre Decathlon (board EU) disparue renvoie 200 avec la liste : faux positif à détecter |
| Ashby (Alan, Doctolib) | oui | oui, sans clé : api.ashbyhq.com/posting-api/job-board/{id} | complet | tout le board en une réponse |
| Lever (Theodo, Pigment) | oui | oui, sans clé : api.lever.co/v0/postings/{id} | non capturé ici (listing seulement) | |
| Workday (Thales, Airbus) | recherche oui | endpoint JSON non documenté /wday/cxs/{tenant}/{site}/jobs (POST), sans clé | détail non testé | peu d'alternances cyber/IA ouvertes fin décembre |
| France Travail (site) | liste oui ; détail des offres partenaires non (chargé en JavaScript) | API officielle sur francetravail.io, inscription + OAuth (non vérifié aujourd'hui) | aucun texte d'offre capturé | toutes les pages détail testées (8) sans texte |
| La bonne alternance | non : site en maintenance du 24/12 12h au 28/12 8h, puis 31/12-04/01 | api.apprentissage.beta.gouv.fr, également en maintenance ; jeton après inscription (non vérifié) | - | à retester après le 04/01 |
| Welcome to the Jungle (pages d'offre) | oui | pas d'API testée ; JSON-LD dans la page (validThrough utile) | complet ou court | robots.txt interdit les URL de recherche (/jobs?query=, /*?) ; les 4 offres cyber testées étaient expirées, aucune retenue |
| APEC | non (403, captcha) | non testée avec succès | - | |
| HelloWork | non (403) | - | - | |
| Indeed | non (403) | - | - | |
| JobTeaser | non (403) | - | - | |
| Meteojob | page 200 | - | non exploitée | |
| agefiph / EDF | 410 / 404 | - | - | liens morts issus de la recherche web |
