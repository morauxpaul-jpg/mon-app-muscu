"""Coquille Android : la version de Capacitor livrée dans l'APK.

L'app 1.0.7 a été compilée avec Capacitor 7.6.6, touché par la faille
GHSA-rvm3-566m-v7fv : un lien piégé pouvait afficher une page extérieure à
l'adresse de l'app, donc avec ses accès (compte, Santé Connect). Corrigé en
7.6.9. L'enveloppe est figée à la compilation : une version qui redescend ne
se verrait qu'une fois l'app installée.
"""
import json
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
PAQUETS = json.loads((RACINE / "package-lock.json").read_text(encoding="utf-8"))["packages"]


def _version(nom):
    return tuple(int(n) for n in PAQUETS[f"node_modules/{nom}"]["version"].split("."))


def test_capacitor_android_sans_la_faille_du_lien_piege():
    assert _version("@capacitor/android") >= (7, 6, 9)


def test_les_paquets_capacitor_avancent_ensemble():
    """Le pont (core), l'outil (cli) et l'app (android) se parlent : même version."""
    assert _version("@capacitor/core") == _version("@capacitor/android") == _version("@capacitor/cli")
