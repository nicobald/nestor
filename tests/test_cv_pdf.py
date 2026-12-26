"""Tests de cv_pdf.py : de vrais PDF fabriqués sur place, aucun appel au modèle.

Lancer : uv run --with pytest python -m pytest tests/
"""

import pytest

import cv
import cv_pdf
import profil


@pytest.fixture(scope="module")
def texte():
    p = profil.charger(profil.EXEMPLE)
    projet, experience = p["projets"][0], p["experiences"][0]
    s = cv.Selection(titre="Alternant sécurité, étudiant à 42", accroche="Cherche une alternance <dès que possible> & plus.",
                     projets=[cv.Bloc(id=projet["id"], faits=[f["id"] for f in projet["faits"]][:3])],
                     experiences=[cv.Bloc(id=experience["id"], faits=[experience["faits"][0]["id"]])],
                     competences=[c["nom"] for c in p["competences"]][:5])
    return cv.en_texte(cv.controler(s, p), p)


def test_le_pdf_tient_en_une_page_et_se_relit_sans_defaut(texte):
    pdf = cv_pdf.en_pdf(cv_pdf.en_html(texte))

    assert pdf.startswith(b"%PDF") and cv_pdf.verifier(pdf, texte) == []


def test_les_caracteres_speciaux_sont_echappes_dans_la_page(texte):
    html = cv_pdf.en_html(texte)

    assert "&lt;dès que possible&gt; &amp; plus." in html and "<dès" not in html


def test_chaque_rubrique_presente_a_son_titre_et_ses_puces(texte):
    html = cv_pdf.en_html(texte)

    assert all(f"<h2>{r}</h2>" in html for r in cv_pdf.RUBRIQUES)
    assert html.count("<ul>") == html.count("</ul>") == 2 and "<img" not in html and "<table" not in html


def test_avec_une_photo_le_texte_se_relit_toujours_sans_defaut(texte, tmp_path):
    import base64
    photo = tmp_path / "photo.png"
    photo.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="))

    html = cv_pdf.en_html(texte, photo)

    assert '<img class="photo"' in html and cv_pdf.verifier(cv_pdf.en_pdf(html), texte) == []


def test_une_photo_absente_donne_un_cv_sans_image(texte, tmp_path):
    assert "<img" not in cv_pdf.en_html(texte, tmp_path / "absente.png")


def test_une_ligne_absente_du_pdf_est_signalee(texte):
    pdf = cv_pdf.en_pdf(cv_pdf.en_html(texte))

    assert cv_pdf.verifier(pdf, texte + "\n- Une ligne que le PDF ne contient pas") == [
        "ligne perdue : Une ligne que le PDF ne contient pas"]


def test_un_cv_lu_dans_le_desordre_est_signale(texte):
    pdf = cv_pdf.en_pdf(cv_pdf.en_html(texte))
    lignes = texte.split("\n")
    a_l_envers = "\n".join([lignes[1], lignes[0]] + lignes[2:])

    assert any(d.startswith("ligne hors de l'ordre") for d in cv_pdf.verifier(pdf, a_l_envers))


def test_un_cv_trop_long_est_signale(texte):
    long = texte + "\n" + "\n".join(f"- Ligne de remplissage numéro {n} pour dépasser la page" for n in range(90))
    html = cv_pdf.en_html(texte).replace("</body>", "".join(f"<p>Ligne de remplissage {n}</p>" for n in range(90)) + "</body>")

    defauts = cv_pdf.verifier(cv_pdf.en_pdf(html), texte)

    assert len(defauts) == 1 and defauts[0].endswith(f"pages au lieu de {cv_pdf.PAGES_MAX}") and long


def blocs(*tailles):
    return [cv.Bloc(id=f"p{n}", faits=[f"f{n}-{i}" for i in range(taille)]) for n, taille in enumerate(tailles)]


def selection_de(projets, experiences=()):
    return cv.Selection(titre="t", accroche="a", projets=list(projets), experiences=list(experiences), competences=[])


def test_raccourcir_retire_d_abord_le_dernier_fait_du_dernier_projet_encore_long():
    court = cv_pdf.raccourcir(selection_de(blocs(4, 3, 2)))

    assert [len(b.faits) for b in court.projets] == [4, 2, 2]


def test_raccourcir_retire_ensuite_le_dernier_projet_puis_les_experiences():
    sans_projet = cv_pdf.raccourcir(selection_de(blocs(2, 2, 2, 2)))
    experiences = cv_pdf.raccourcir(selection_de(blocs(2, 2, 2), blocs(3, 2)))

    assert len(sans_projet.projets) == 3
    assert [len(b.faits) for b in experiences.experiences] == [3, 1]


def test_raccourcir_s_arrete_quand_il_ne_reste_que_le_minimum():
    assert cv_pdf.raccourcir(selection_de(blocs(2, 2, 2), blocs(1, 1))) is None


def test_ajuster_coupe_jusqu_a_tenir_sur_une_page(monkeypatch):
    longueurs = []
    monkeypatch.setattr(cv, "en_texte", lambda s, p: str(sum(len(b.faits) for b in s.projets)))
    monkeypatch.setattr(cv_pdf, "en_html", lambda texte, photo=None: texte)
    monkeypatch.setattr(cv_pdf, "PAGES_MAX", 1)
    monkeypatch.setattr(cv_pdf, "en_pdf", lambda html: html)
    monkeypatch.setattr(cv_pdf, "pages", lambda pdf: longueurs.append(int(pdf)) or (2 if int(pdf) > 7 else 1))

    ajustee = cv_pdf.ajuster(selection_de(blocs(4, 4, 2)), {})

    assert [len(b.faits) for b in ajustee.projets] == [3, 2, 2] and longueurs[:4] == [10, 9, 8, 7]


def test_ajuster_evite_une_derniere_page_presque_vide(monkeypatch):
    monkeypatch.setattr(cv, "en_texte", lambda s, p: str(sum(len(b.faits) for b in s.projets)))
    monkeypatch.setattr(cv_pdf, "en_html", lambda texte, photo=None: texte)
    monkeypatch.setattr(cv_pdf, "en_pdf", lambda html: html)
    monkeypatch.setattr(cv_pdf, "PAGES_MAX", 2)
    monkeypatch.setattr(cv_pdf, "pages", lambda pdf: 2 if int(pdf) > 8 else 1)

    presque = cv_pdf.ajuster(selection_de(blocs(4, 4, 2)), {})       # 10 lignes : 2 de trop pour une page
    franchement = cv_pdf.ajuster(selection_de(blocs(4, 4, 4, 4)), {})  # 16 lignes : vraiment deux pages

    assert sum(len(b.faits) for b in presque.projets) == 8
    assert sum(len(b.faits) for b in franchement.projets) == 16


@pytest.mark.parametrize("ligne, titre, detail", [
    ("Vendeur, Sixt, Monaco (2021 - 2025 (4 ans))", "Vendeur, Sixt, Monaco", "(2021 - 2025 (4 ans))"),
    ("Maître-nageur (saisonnier), Camping (2016 - 2019)", "Maître-nageur (saisonnier), Camping", "(2016 - 2019)"),
    ("Nestor (depuis 2026) : Python, MCP", "Nestor", "(depuis 2026) : Python, MCP"),
    ("Sans parenthèse", "Sans parenthèse", ""),
])
def test_l_en_tete_d_un_bloc_est_coupe_au_bon_endroit(ligne, titre, detail):
    assert cv_pdf._titre_et_detail(ligne) == (titre, detail)


def test_un_mot_a_trait_d_union_ne_peut_pas_etre_coupe_en_fin_de_ligne():
    assert cv_pdf._h("orchestration multi-agents & RAG") == (
        'orchestration <span class="nb">multi-agents</span> &amp; RAG')


def test_la_lettre_en_pdf_garde_ses_paragraphes_et_tient_en_une_page():
    texte = "Camille Exemple\ncamille@exemple.fr\n\nObjet : Candidature\n\nMadame, Monsieur,\n\nPremier paragraphe multi-agents.\n\nSecond.\n\nCamille Exemple"

    html = cv_pdf.lettre_en_html(texte)

    assert html.count("<p>") == 5 and '<span class="nb">multi-agents</span>' in html
    assert cv_pdf.pages(cv_pdf.en_pdf(html)) == 1


def test_les_titres_de_paragraphe_de_la_lettre_sont_en_gras():
    html = cv_pdf.lettre_en_html("Camille\nmail\n\n**Votre besoin.** Ma preuve & plus.")

    assert "<strong>Votre besoin.</strong> Ma preuve &amp; plus." in html
