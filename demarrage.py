"""Le service met une demi-minute à démarrer : on l'attend, au lieu de dire tout de suite qu'il ne répond pas."""

PATIENCE = 60.0     # secondes : le démarrage en prend environ 35
PAS = 2.0           # secondes entre deux essais


def attendre(pret, prevenir, dormir, horloge, patience: float = PATIENCE, pas: float = PAS) -> bool:
    """Vrai dès que `pret()` l'est. S'il faut attendre, `prevenir()` est appelé une fois. Faux si la patience s'épuise."""
    if pret():
        return True
    prevenir()
    limite = horloge() + patience
    while horloge() < limite:
        dormir(pas)
        if pret():
            return True
    return False
