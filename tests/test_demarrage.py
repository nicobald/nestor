import demarrage


class Montre:
    """Un temps de théâtre : dormir l'avance, sans attendre pour de vrai."""

    def __init__(self):
        self.t, self.siestes = 0.0, []

    def dormir(self, secondes):
        self.siestes.append(secondes)
        self.t += secondes


def essai(pret_apres):
    """Lance l'attente d'un service qui devient prêt après `pret_apres` secondes (None : jamais)."""
    montre, prevenu = Montre(), []
    pret = lambda: pret_apres is not None and montre.t >= pret_apres
    issue = demarrage.attendre(pret, lambda: prevenu.append(montre.t), montre.dormir, lambda: montre.t, patience=60, pas=2)
    return issue, prevenu, montre


def test_un_service_deja_pret_ne_fait_ni_attendre_ni_prevenir():
    issue, prevenu, montre = essai(0)

    assert issue is True and prevenu == [] and montre.siestes == []


def test_un_service_qui_demarre_est_attendu_et_l_on_previent_une_seule_fois():
    issue, prevenu, montre = essai(35)

    assert issue is True and prevenu == [0.0] and montre.t == 36


def test_un_service_qui_ne_vient_pas_epuise_la_patience_sans_la_depasser():
    issue, prevenu, montre = essai(None)

    assert issue is False and prevenu == [0.0] and montre.t == 60
