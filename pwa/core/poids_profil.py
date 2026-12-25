"""La dernière pesée fait foi : elle met à jour le profil et ses cibles.

Vivait dans `routes/progres.py` ; la page Santé en a besoin aussi, et une
route n'en importe pas une autre (tests/test_couche_seance.py).
"""
import logging

from core.data import get_profile, get_prog, list_body_weight, save_profile
from core.nutrition_cibles import compute_targets, custom_cal

logger = logging.getLogger(__name__)


def suivre_la_derniere_pesee():
    """Recopie la dernière pesée dans profiles.poids_kg et recalcule le TDEE /
    la cible calorique (nutrition) pour qu'ils suivent le poids réel."""
    entries = list_body_weight(limit=1)
    if not entries:
        return
    latest = entries[-1]["poids_kg"]
    profile = get_profile() or {}
    if abs(float(profile.get("poids_kg") or 0) - latest) < 0.05:
        return
    fields = {"poids_kg": latest}
    try:
        targets = compute_targets({**profile, "poids_kg": latest}, custom_cal(get_prog()))
        if targets:
            fields["tdee"] = targets["tdee"]
            fields["calories_cible"] = targets["calories_cible"]
    except Exception as e:  # le poids doit être sauvé même si le calcul échoue
        logger.error("suivre_la_derniere_pesee targets FAILED: %s", e)
    save_profile(fields)
