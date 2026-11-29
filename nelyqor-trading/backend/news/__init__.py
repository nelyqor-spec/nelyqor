"""Actualités crypto pour l'application (refonte graphique) — module INDÉPENDANT, sans influence sur le trading.

Il réutilise en LECTURE SEULE la collecte d'événements existante (`backend/events`, figée : jamais modifiée) et
produit un flux d'affichage (`feed.build_feed`). Il ne lit ni n'écrit la base du moteur ; le moteur ne le lit pas.
Toute influence des actualités sur les transactions relève d'une validation séparée.
"""
