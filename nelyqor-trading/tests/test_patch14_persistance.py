"""PATCH 14 (dernière correction) : apprentissage persistant, restauration, absence de doublons, sauvegardes."""
from __future__ import annotations

import sqlite3

from backend.execution.sortie_dynamique import ObservateurSorties, Rachat, SuiviDynamique
from backend.storage.db import MIGRATIONS, Database
from backend.strategies import persistance
from backend.strategies.adaptatif_direct import ObservateurAdaptatif
from backend.strategies.adaptative import FRAIS_TAKER, N_MIN_APPRENTISSAGE
from backend.strategies.anticipation import ObservateurAnticipation


def _observateurs(db):
    j = lambda o: None  # noqa: E731
    ad, so, an = ObservateurAdaptatif(j), ObservateurSorties(j), ObservateurAnticipation(j)
    persistance.restaurer(db, ad, so, an)
    ad.apprentissage.enregistrer = lambda i, c, n, d: persistance.enregistrer(db, "adaptatif", i, c, d.get("marche"), 1, n, d)
    return ad, so, an


def test_apprentissage_et_portefeuilles_restaures_apres_redemarrage(tmp_path):
    chemin = tmp_path / "engine.db"
    db = Database(chemin)
    ad, so, an = _observateurs(db)
    for k in range(35):
        assert ad.apprentissage.ajouter("rebond_support|lateral", 0.004, f"BTC-EUR|rebond_support|{k}", {"marche": "BTC-EUR"})
    pf = ad.portefeuilles["500"]
    assert pf.acheter("ETH-EUR", 2000.0, 100.0, FRAIS_TAKER, 10, {"configuration": "rebond_support", "regime": "lateral"})
    ad.suivis[("500", "ETH-EUR")] = SuiviDynamique(2000.0, 1960.0, pic=2050.0)
    ad.portefeuilles["100"].vendre("X", 1, FRAIS_TAKER, 1, "rien")          # aucune position : sans effet
    so.apres_vente["simulation|SOL-EUR|5"] = {"marche": "SOL-EUR", "strategie": "swing", "raisons": ["r"],
                                               "rachat": Rachat(150.0, 5, 148.0, 6), "evolution": {"300": -0.01},
                                               "prix_rachat": None, "t_rachat": None, "raisons_rachat": None, "vu_ms": 5}
    an.clos.append({"id": "a1", "methode": "anticipee", "marche": "Z-EUR", "entree": 1, "sortie": 1.1, "rendement": 0.08,
                    "duree_s": 30, "raison": "stop", "brutal": False})
    persistance.sauver(db, 1000, ad, so, an)
    especes = pf.especes
    db.close()

    db2 = Database(chemin)                                   # « redémarrage » : nouveaux objets, même base
    ad2, so2, an2 = _observateurs(db2)
    esp = ad2.apprentissage.esperance("rebond_support|lateral")
    assert esp["n"] == 35 and esp["autorise"]               # connaissances conservées
    assert ad2.portefeuilles["500"].especes == especes and "ETH-EUR" in ad2.portefeuilles["500"].positions
    assert ad2.portefeuilles["100"].especes == 100.0
    assert ad2.suivis[("500", "ETH-EUR")].pic == 2050.0
    assert isinstance(so2.apres_vente["simulation|SOL-EUR|5"]["rachat"], Rachat)
    assert an2.clos[0]["id"] == "a1"
    stats = {(r["source"], r["cle"]): r for r in persistance.statistiques(db2)}
    assert stats[("adaptatif", "rebond_support|lateral")]["reussites"] == 35
    assert stats[("anticipation", "anticipee")]["n"] == 1


def test_aucun_doublon_meme_apres_plusieurs_reprises(tmp_path):
    chemin = tmp_path / "engine.db"
    for _ in range(3):
        db = Database(chemin)
        ad, so, an = _observateurs(db)
        ad.apprentissage.ajouter("x|lateral", -0.01, "M|x|1", {"marche": "M"})   # même observation à chaque reprise
        an.clos = [{"id": "c1", "methode": "acceleration", "marche": "M", "rendement": -0.02}]
        persistance.sauver(db, 5, ad, so, an)
        persistance.sauver(db, 6, ad, so, an)
        db.close()
    db = Database(chemin)
    assert db.one("SELECT COUNT(*) n FROM apprentissage WHERE source='adaptatif'")["n"] == 1
    assert db.one("SELECT COUNT(*) n FROM apprentissage WHERE source='anticipation'")["n"] == 1
    ad, _, _ = _observateurs(db)
    assert ad.apprentissage.esperance("x|lateral")["n"] == 1


def test_seuils_de_validation_inchanges():
    assert N_MIN_APPRENTISSAGE == 30
    ad = ObservateurAdaptatif(lambda o: None)
    for k in range(29):
        ad.apprentissage.ajouter("y|lateral", 0.01, str(k))
    assert not ad.apprentissage.esperance("y|lateral")["autorise"]


def test_migration_d_une_base_existante_du_serveur(tmp_path):
    """Base au schéma v3 (version actuellement déployée) avec des données : migrée vers v4 sans perte."""
    chemin = tmp_path / "engine.db"
    c = sqlite3.connect(chemin)
    for i, sql in enumerate(MIGRATIONS[:3], start=1):
        c.executescript(sql)
        c.execute(f"PRAGMA user_version={i}")
    c.execute("INSERT INTO opportunites(id,ts,marche,conditions,raisons) VALUES('o1',1,'BTC-EUR','{}','[]')")
    c.commit()
    c.close()
    db = Database(chemin)
    assert db.one("PRAGMA user_version")[0] == len(MIGRATIONS) == 5  # PATCH 30 : table bilans_quotidiens
    assert db.one("SELECT COUNT(*) n FROM opportunites")["n"] == 1
    ad, so, an = _observateurs(db)                           # aucun état antérieur : départ propre, sans erreur
    assert ad.portefeuilles["100"].especes == 100.0 and not ad.apprentissage.resultats


def test_sauvegarde_de_la_base_contient_l_apprentissage(tmp_path):
    db = Database(tmp_path / "engine.db")
    ad, so, an = _observateurs(db)
    ad.apprentissage.ajouter("z|haussier", 0.002, "id1", {"marche": "A"})
    persistance.sauver(db, 1, ad, so, an)
    db.backup_to(tmp_path / "copie.db")
    c = Database(tmp_path / "copie.db")
    assert c.one("SELECT COUNT(*) n FROM apprentissage")["n"] == 1
    assert c.kv_get(persistance.CLE_KV)["adaptatif"]["portefeuilles"]["500"]["capital"] == 500.0


def test_signaux_en_cours_non_reconstitues(tmp_path):
    db = Database(tmp_path / "engine.db")
    ad, so, an = _observateurs(db)
    ad.virtuels.append({"marche": "A", "configuration": "x", "cle": "x|lateral", "t": 1, "entree": None, "suivi": None,
                        "sigma": 0.0, "co": 0.003})
    persistance.sauver(db, 1, ad, so, an)
    ad2, _, _ = _observateurs(db)
    assert ad2.virtuels == []                                # jamais complétés après coup


async def test_moteur_sauve_et_restaure_l_apprentissage_au_redemarrage(tmp_path):
    """PATCH 15 : les portefeuilles adaptatifs sont ARRÊTÉS. Leur état et leur apprentissage, écrits par une version
    précédente, sont archivés une seule fois et conservés tels quels ; aucun euro virtuel n'atteint le principal."""
    from backend.runner import Engine
    from tests.test_patch13_petites_positions import _position
    eng, db, clock, _ = await _position(tmp_path, "6")
    assert eng.adaptatif is None
    ancien = ObservateurAdaptatif(lambda o: None)                        # état laissé par la version précédente
    ancien.portefeuilles["100"].acheter("SOL-EUR", 150.0, 20.0, FRAIS_TAKER, 1, {"configuration": "c", "regime": "r"})
    db.kv_set("observateurs_etat", persistance.instantane(ancien, None, None))
    db.kv_set("haute_frequence", {"adaptatif": ancien.etat()})
    persistance.enregistrer(db, "adaptatif", "SOL-EUR|cassure_resistance|1", "cassure_resistance|lateral", "SOL-EUR", 1,
                            -0.004, {"marche": "SOL-EUR"})
    fills_avant = db.q("SELECT * FROM fills")
    # 1) échec d'archivage simulé : rien n'est annoncé, les données d'origine restent, alerte et nouvelle tentative
    vrai_kv_set = db.kv_set

    def kv_set_en_panne(k, v, now_ms=0):
        if k == "archive_adaptatifs":
            raise OSError("disque indisponible")
        return vrai_kv_set(k, v, now_ms)

    db.kv_set = kv_set_en_panne
    eng_ko = Engine(eng.s, db, eng.rest, clock, state_key=getattr(eng, "state_key", None))
    db.kv_set = vrai_kv_set
    assert eng_ko.adaptatif is None and db.kv_get("archive_adaptatifs") is None
    assert db.kv_get("archive_adaptatifs_statut")["statut"] == "echec"
    assert "SOL-EUR" in db.kv_get("observateurs_etat")["adaptatif"]["portefeuilles"]["100"]["positions"]
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE dedup_key='archive-adaptatifs-echec'")["n"] == 1
    eng_ko.publier_haute_frequence()
    assert db.kv_get("haute_frequence")["adaptatif"]["portefeuilles"]["100"]     # dernière publication conservée
    eng_ko.sauver_apprentissage()                            # nouvelle tentative automatique : réussie
    assert db.kv_get("archive_adaptatifs_statut")["statut"] == "reussi"
    db.exec("DELETE FROM kv WHERE k IN ('archive_adaptatifs', 'archive_adaptatifs_statut')")
    # 2) archivage normal
    eng2 = Engine(eng.s, db, eng.rest, clock, state_key=getattr(eng, "state_key", None))
    assert eng2.adaptatif is None
    assert db.kv_get("archive_adaptatifs_statut")["statut"] == "reussi"
    arch = db.kv_get("archive_adaptatifs")
    assert arch["etat"]["portefeuilles"]["100"]["positions"]["SOL-EUR"] and arch["apprentissage"][0]["n"] == 1
    clock.advance(61_000)
    await eng2.step()                                        # le cycle écrit l'instantané : l'état archivé reste
    assert "SOL-EUR" in db.kv_get("observateurs_etat")["adaptatif"]["portefeuilles"]["100"]["positions"]
    assert db.one("SELECT COUNT(*) n FROM apprentissage WHERE source='adaptatif'")["n"] == 1
    Engine(eng.s, db, eng.rest, clock, state_key=getattr(eng, "state_key", None))
    assert db.kv_get("archive_adaptatifs")["arrete_ms"] == arch["arrete_ms"]   # archive écrite une seule fois
    assert [dict(r) for r in db.q("SELECT * FROM fills")] == [dict(r) for r in fills_avant]
    assert eng2.real_exec is None                            # trading réel toujours désactivé
