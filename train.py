"""
Trains, selects and tests the models that forecast the groundwater depth 1, 3 and 5 years ahead.

The years are split in three parts, always by time:
- train:      up to 2003 -> the models learn here
- validation: 2004-2008  -> here I choose the model (or the baseline)
- test:       2009-2015  -> looked at only once, at the end, to report the result

The baseline says "the depth stays the same as the last known year". If no
model beats it on the validation years, the baseline is used for that
horizon: a model that does not beat it is not worth using.

Run it with: python train.py
"""

import json
from pathlib import Path

import joblib
import matplotlib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error

from features import FEATURES, costruisci_tabella, leggi_misure, togli_duplicati, ultimi_valori

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

FINE_TRAIN = 2003
FINE_VALIDAZIONE = 2008
ORIZZONTI = [1, 3, 5]
BASELINE = "Baseline"
POZZO_ESEMPIO = "IND1014"
RIGHE_GREZZE = 29172  # rows downloaded by pipeline.py before the quality rules (see README)


def nuovi_modelli() -> dict:
    """
    Returns a fresh copy of the models to compare.

    The Gradient Boosting uses loss="absolute_error": it minimises the same
    error we use to judge it (MAE), and the few wells that jump by 10-20 m
    in one year weigh less than with the squared error.
    """
    return {
        "Linear Regression": LinearRegression(),
        "Gradient Boosting": HistGradientBoostingRegressor(
            loss="absolute_error", max_depth=3, learning_rate=0.05, max_iter=200, random_state=42
        ),
    }


def dividi(tab: pd.DataFrame, orizzonte: int) -> dict:
    """
    Splits the table by time.

    The training years end orizzonte - 1 years earlier, so that the model
    never sees data after the moment the forecast is made (for 5 years
    ahead, the forecast of 2009 is made in 2004).

    Args:
        tab: training table from costruisci_tabella.
        orizzonte: how many years ahead we predict.

    Returns:
        Dictionary with train, validazione, train_completo (train +
        validation, used before the test) and test.
    """
    ritardo = orizzonte - 1
    return {
        "train": tab[tab["anno"] <= FINE_TRAIN - ritardo],
        "validazione": tab[(tab["anno"] > FINE_TRAIN) & (tab["anno"] <= FINE_VALIDAZIONE)],
        "train_completo": tab[tab["anno"] <= FINE_VALIDAZIONE - ritardo],
        "test": tab[tab["anno"] > FINE_VALIDAZIONE],
    }


def prevedi(modello, righe: pd.DataFrame) -> pd.Series:
    """Predicted depth = last known depth + predicted change (change = 0 for the baseline)."""
    if modello is None:
        return righe["lag_1"]
    return righe["lag_1"] + modello.predict(righe[FEATURES])


def errori(reale: pd.Series, previsto: pd.Series) -> tuple[float, float]:
    """Returns MAE and RMSE in metres."""
    return mean_absolute_error(reale, previsto), float(np.sqrt(mean_squared_error(reale, previsto)))


def allena(misure: pd.DataFrame) -> pd.DataFrame:
    """
    Runs the whole comparison and saves models, results and charts.

    Args:
        misure: output of leggi_misure.

    Returns:
        Table of the results (one row per horizon and model).
    """
    righe_valide = len(misure)
    pozzi_prima = misure["ow_id"].nunique()
    misure = togli_duplicati(misure)
    risultati = []
    finali = {}

    for h in ORIZZONTI:
        tab = costruisci_tabella(misure, h)
        parti = dividi(tab, h)
        print(f"\n{h} anni avanti -> train {len(parti['train'])} | validazione {len(parti['validazione'])} | test {len(parti['test'])}")

        # 1. Choose on the validation years.
        val = parti["validazione"]
        mae_val = {BASELINE: errori(val["wl_mbgl"], prevedi(None, val))[0]}
        for nome, modello in nuovi_modelli().items():
            modello.fit(parti["train"][FEATURES], parti["train"]["target_delta"])
            mae_val[nome] = errori(val["wl_mbgl"], prevedi(modello, val))[0]
        scelto = min(mae_val, key=mae_val.get)

        # 2. Retrain on train + validation and measure once on the test years.
        test = parti["test"]
        mae_base_test = errori(test["wl_mbgl"], prevedi(None, test))[0]
        for nome in mae_val:
            modello = None
            if nome != BASELINE:
                modello = nuovi_modelli()[nome]
                modello.fit(parti["train_completo"][FEATURES], parti["train_completo"]["target_delta"])
            mae_test, rmse_test = errori(test["wl_mbgl"], prevedi(modello, test))
            risultati.append({
                "orizzonte_anni": h,
                "modello": nome,
                "MAE_validazione_m": round(mae_val[nome], 3),
                "MAE_test_m": round(mae_test, 3),
                "RMSE_test_m": round(rmse_test, 3),
                "errore_in_meno_vs_baseline_%": round((mae_base_test - mae_test) / mae_base_test * 100, 1),
                "scelto": nome == scelto,
            })

        # 3. Final model for the API, trained on all the years (None = baseline).
        finale = None
        if scelto != BASELINE:
            finale = nuovi_modelli()[scelto]
            finale.fit(tab[FEATURES], tab["target_delta"])
        finali[h] = {"modello": finale, "nome": scelto}
        print(f"Scelto in validazione: {scelto}")

    risultati = pd.DataFrame(risultati)
    risultati.to_csv("risultati_ml.csv", index=False)
    print("\n" + risultati.to_string(index=False))

    grafico_confronto(risultati)
    test_1, previsioni_1 = previsioni_test_1_anno(misure)
    grafico_reale_vs_previsto(test_1, previsioni_1)
    grafico_pozzo(misure, test_1, previsioni_1)

    joblib.dump({"modelli": finali, "features": FEATURES}, "modello.joblib")
    ultimi = ultimi_valori(misure)
    ultimi.to_csv("input_previsioni.csv", index=False)
    esporta_sito(misure, ultimi, finali, risultati, righe_valide, pozzi_prima - misure["ow_id"].nunique())
    return risultati


def esporta_sito(misure: pd.DataFrame, ultimi: pd.DataFrame, finali: dict, risultati: pd.DataFrame,
                 righe_valide: int, duplicati: int) -> None:
    """
    Writes the website docs/index.html: the template in sito/ with all the data inside.

    The page needs no server, so GitHub Pages can publish the docs folder as it is.

    Args:
        misure: clean series (output of togli_duplicati).
        ultimi: output of ultimi_valori.
        finali: model chosen for each horizon (None = baseline).
        risultati: table of the results.
        righe_valide: valid rows before removing the duplicates.
        duplicati: number of duplicate wells removed.
    """
    anno0, anno1 = int(misure["anno"].min()), int(misure["anno"].max())
    pozzi = []
    for ow_id, g in misure.groupby("ow_id"):
        valori = g.set_index("anno")["wl_mbgl"]
        y0 = int(valori.index.min())
        pozzi.append({
            "id": ow_id, "la": round(float(g["lat"].iloc[0]), 4), "lo": round(float(g["longi"].iloc[0]), 4), "y0": y0,
            "v": [None if a not in valori.index else round(float(valori[a]), 2) for a in range(y0, int(valori.index.max()) + 1)],
        })

    previsioni = {ow_id: {} for ow_id in ultimi["ow_id"]}
    for h, scelto in finali.items():
        variazione = 0 if scelto["modello"] is None else scelto["modello"].predict(ultimi[FEATURES])
        for ow_id, valore in zip(ultimi["ow_id"], ultimi["lag_1"] + variazione):
            previsioni[ow_id][str(h)] = round(float(valore), 2)

    dati = {
        "anno0": anno0, "anno1": anno1, "pozzi": pozzi, "previsioni": previsioni,
        "modelli": {str(h): s["nome"] for h, s in finali.items()},
        "risultati": [
            {"h": int(r["orizzonte_anni"]), "modello": r["modello"], "val": float(r["MAE_validazione_m"]),
             "test": float(r["MAE_test_m"]), "rmse": float(r["RMSE_test_m"]),
             "diff": float(r["errore_in_meno_vs_baseline_%"]), "scelto": bool(r["scelto"])}
            for _, r in risultati.iterrows()
        ],
        "righe_grezze": RIGHE_GREZZE, "righe_valide": righe_valide, "duplicati": duplicati,
        "geo": json.loads(Path("sito/geo_base.json").read_text(encoding="utf-8")),
    }
    testo = json.dumps(dati, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    pagina = Path("sito/template.html").read_text(encoding="utf-8").replace("__DATI__", testo)
    Path("docs").mkdir(exist_ok=True)
    Path("docs/index.html").write_text(pagina, encoding="utf-8")
    print(f"Sito scritto in docs/index.html ({len(pagina) // 1024} KB)")


def grafico_confronto(risultati: pd.DataFrame) -> None:
    """Bar chart: how much smaller the error of each model is than the baseline, on the test years."""
    modelli = [m for m in risultati["modello"].unique() if m != BASELINE]
    larghezza = 0.35
    x = np.arange(len(ORIZZONTI))

    fig, ax = plt.subplots(figsize=(8, 4.8))
    for i, nome in enumerate(modelli):
        righe = risultati[risultati["modello"] == nome].set_index("orizzonte_anni").loc[ORIZZONTI]
        valori = righe["errore_in_meno_vs_baseline_%"].to_numpy()
        barre = ax.bar(x + (i - 0.5) * larghezza, valori, larghezza, label=nome, color=COLORI[nome])
        for barra, v, scelto in zip(barre, valori, righe["scelto"]):
            testo = f"{v:+.1f}%" + ("  ✓" if scelto else "")
            ax.annotate(testo, (barra.get_x() + barra.get_width() / 2, v),
                        xytext=(0, 4 if v >= 0 else -14), textcoords="offset points",
                        ha="center", fontsize=9)

    ax.axhline(0, color="black", linewidth=1)
    ax.margins(y=0.15)
    ax.set_xticks(x, [f"{h} anno" if h == 1 else f"{h} anni" for h in ORIZZONTI])
    ax.set_ylabel("Errore in meno rispetto alla baseline (%)")
    ax.set_title("Test 2009-2015: sopra lo zero il modello batte \"uguale all'ultimo anno\"\n✓ = scelto sugli anni di validazione 2004-2008", fontsize=10)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig("errore_per_orizzonte.png", dpi=150)
    plt.close(fig)


def previsioni_test_1_anno(misure: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """
    Trains every model for 1 year ahead on train + validation and predicts the test years.

    Args:
        misure: output of togli_duplicati.

    Returns:
        (test rows, dictionary model name -> predicted depth), baseline included.
    """
    parti = dividi(costruisci_tabella(misure, 1), 1)
    test = parti["test"]
    previsioni = {BASELINE: prevedi(None, test)}
    for nome, modello in nuovi_modelli().items():
        modello.fit(parti["train_completo"][FEATURES], parti["train_completo"]["target_delta"])
        previsioni[nome] = prevedi(modello, test)
    return test, previsioni


COLORI = {BASELINE: "#9aa4b2", "Linear Regression": "#e07b39", "Gradient Boosting": "#1f6feb"}


def grafico_reale_vs_previsto(test: pd.DataFrame, previsioni: dict) -> None:
    """One panel per model: real vs predicted depth, 1 year ahead, test years."""
    fig, assi = plt.subplots(1, len(previsioni), figsize=(13, 4.8), sharex=True, sharey=True)
    limite = [0, max(test["wl_mbgl"].max(), max(p.max() for p in previsioni.values())) * 1.03]

    for ax, (nome, previsto) in zip(assi, previsioni.items()):
        mae, _ = errori(test["wl_mbgl"], previsto)
        ax.scatter(test["wl_mbgl"], previsto, s=7, alpha=0.35, color=COLORI[nome])
        ax.plot(limite, limite, color="black", linewidth=0.8)
        ax.set_title(f"{nome}\nMAE {mae:.3f} m", fontsize=10)
        ax.set_xlabel("Profondità reale (m)")
        ax.set_xlim(limite)
        ax.set_ylim(limite)
        ax.spines[["top", "right"]].set_visible(False)
    assi[0].set_ylabel("Profondità prevista (m)")
    fig.suptitle("1 anno avanti, test 2009-2015: sulla linea nera la previsione è perfetta", fontsize=11)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig("reale_vs_previsto.png", dpi=150)
    plt.close(fig)


def grafico_pozzo(misure: pd.DataFrame, test: pd.DataFrame, previsioni: dict) -> None:
    """Line chart for one well: real depth and the 1-year-ahead forecasts of every model on the test years."""
    pozzo = misure[misure["ow_id"] == POZZO_ESEMPIO].sort_values("anno")
    righe = test["ow_id"] == POZZO_ESEMPIO
    if pozzo.empty or not righe.any():
        print(f"Grafico del pozzo saltato: {POZZO_ESEMPIO} non ha anni di test")
        return

    stili = {BASELINE: "s--", "Linear Regression": "^-", "Gradient Boosting": "o-"}
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.plot(pozzo["anno"], pozzo["wl_mbgl"], color="black", linewidth=1.8, label="Profondità reale")
    for nome, previsto in previsioni.items():
        ax.plot(test.loc[righe, "anno"], previsto[righe], stili[nome], color=COLORI[nome], markersize=5, label=nome)
    ax.axvspan(FINE_VALIDAZIONE + 0.5, test.loc[righe, "anno"].max() + 0.5, color="#1f6feb", alpha=0.06)
    ax.invert_yaxis()  # deeper water lower in the chart
    ax.set_xlabel("Anno")
    ax.set_ylabel("Profondità della falda (m sotto il suolo)")
    ax.set_title(f"Pozzo {POZZO_ESEMPIO}: previsioni a 1 anno sugli anni di test (area colorata)", fontsize=10)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig("esempio_pozzo.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    from pipeline import connetti

    allena(leggi_misure(connetti()))
