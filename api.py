"""
REST API that returns the forecast of the groundwater depth of a well, 1, 3 or 5 years ahead.

Uses the files created by train.py (modello.joblib and input_previsioni.csv),
so it does not need the database. Only wells measured in the last year of
the data can be predicted. For a horizon where no model beat the baseline on
the validation years, the answer is the baseline (last measured depth).

Run it with: python api.py
Try it:      http://127.0.0.1:5000/predict/IND1014?anni=5
"""

import joblib
import pandas as pd
from flask import Flask, jsonify, request

app = Flask(__name__)

pacchetto = joblib.load("modello.joblib")
modelli = pacchetto["modelli"]
features = pacchetto["features"]
ultimi = pd.read_csv("input_previsioni.csv", dtype={"ow_id": str})


@app.get("/health")
def health():
    """Checks that the API is running."""
    return jsonify(status="ok", orizzonti=sorted(modelli))


@app.get("/pozzi")
def pozzi():
    """Lists the wells that can be predicted."""
    return jsonify(pozzi=ultimi["ow_id"].tolist())


@app.get("/predict/<ow_id>")
def predict(ow_id: str):
    """Returns the last measured depth and the predicted depth N years later (?anni=1, 3 or 5)."""
    anni = request.args.get("anni", default=1, type=int)
    if anni not in modelli:
        return jsonify(errore=f"anni deve essere uno di {sorted(modelli)}"), 400

    riga = ultimi[ultimi["ow_id"] == ow_id]
    if riga.empty:
        return jsonify(errore=f"Pozzo {ow_id} non trovato o non misurato negli ultimi 3 anni dei dati"), 404

    modello = modelli[anni]["modello"]  # None = baseline: the depth stays the same
    variazione = 0.0 if modello is None else float(modello.predict(riga[features])[0])
    ultima = float(riga["lag_1"].iloc[0])
    ultimo_anno = int(riga["ultimo_anno"].iloc[0])

    return jsonify(
        ow_id=ow_id,
        ultimo_anno=ultimo_anno,
        ultima_profondita_m=round(ultima, 2),
        anno_previsto=ultimo_anno + anni,
        profondita_prevista_m=round(ultima + variazione, 2),
        modello=modelli[anni]["nome"],
    )


if __name__ == "__main__":
    app.run(debug=True)
