"""
Builds the training table for the groundwater forecast.

Reads the valid measurements from MySQL (tables misure and pozzi), removes
duplicate wells and turns the data into one row per well per year, with the
depth of the 3 last known years and the trend of the nearby wells as
features. The model learns the CHANGE of depth between the last known year
and the year to predict, not the depth itself.
"""

import numpy as np
import pandas as pd
from sqlalchemy.engine import Engine

ANNI_LAG = 3
RAGGIO_VICINI_KM = 25

FEATURES = [
    "lag_1", "lag_2", "lag_3", "trend_1", "trend_3",
    "trend_vicini", "trend_regione", "lat", "longi",
]


def leggi_misure(engine: Engine) -> pd.DataFrame:
    """
    Reads the valid measurements joined with the position of each well.

    Args:
        engine: connection to the database falde.

    Returns:
        One row per well per year, with the columns ow_id, anno, wl_mbgl,
        lat and longi.
    """
    query = """
        select m.ow_id, year(m.numero_data) as anno, m.wl_mbgl, p.lat, p.longi
        from misure m
        join pozzi p on p.ow_id = m.ow_id
    """
    df = pd.read_sql(query, engine)
    df["wl_mbgl"] = df["wl_mbgl"].astype(float)  # DECIMAL arrives as object

    # Safety net: if a well had two measurements in the same year, keep the mean.
    df = df.groupby(["ow_id", "anno"], as_index=False).agg(
        wl_mbgl=("wl_mbgl", "mean"), lat=("lat", "first"), longi=("longi", "first")
    )
    return df


def distanze_km(lat: np.ndarray, longi: np.ndarray) -> np.ndarray:
    """
    Distance in km between every pair of points (haversine formula).

    Args:
        lat, longi: coordinates in decimal degrees.

    Returns:
        Square matrix: element [i, j] is the distance between point i and point j.
    """
    lat, longi = np.radians(lat), np.radians(longi)
    d_lat = lat[:, None] - lat[None, :]
    d_lon = longi[:, None] - longi[None, :]
    a = np.sin(d_lat / 2) ** 2 + np.cos(lat[:, None]) * np.cos(lat[None, :]) * np.sin(d_lon / 2) ** 2
    return 6371 * 2 * np.arcsin(np.sqrt(a))


def togli_duplicati(df: pd.DataFrame) -> pd.DataFrame:
    """
    Removes wells that are a copy of another well with a different code.

    Two wells are the same well when they are less than 10 km apart, have at
    least 5 years in common and at least 80% of those years have the same
    value. Of the two, the one with fewer measurements is removed.

    Args:
        df: output of leggi_misure.

    Returns:
        Same table without the copies.
    """
    pozzi = df.groupby("ow_id").agg(lat=("lat", "first"), longi=("longi", "first"), n=("anno", "size"))
    serie = df.pivot(index="anno", columns="ow_id", values="wl_mbgl")
    dist = distanze_km(pozzi["lat"].to_numpy(), pozzi["longi"].to_numpy())
    codici = pozzi.index.to_list()

    copie = set()
    for i, a in enumerate(codici):
        for j in range(i + 1, len(codici)):
            b = codici[j]
            if dist[i, j] >= 10:
                continue
            comuni = serie[[a, b]].dropna()
            if len(comuni) >= 5 and np.isclose(comuni[a], comuni[b], atol=0.005).mean() >= 0.8:
                copie.add(a if pozzi.loc[a, "n"] < pozzi.loc[b, "n"] else b)

    print(f"Pozzi duplicati tolti: {len(copie)} {sorted(copie)}")
    return df[~df["ow_id"].isin(copie)].reset_index(drop=True)


def aggiungi_lag(df: pd.DataFrame, orizzonte: int = 1) -> pd.DataFrame:
    """
    Adds to every row the depth of the last known years.

    With orizzonte = 1 the last known year is the year before; with
    orizzonte = 5 it is 5 years before (we predict 5 years ahead).
    lag_1 is the last known year, lag_2 the year before it, lag_3 the one
    before that. The join is on (ow_id, anno), so if a year is missing the
    lag stays empty instead of taking a wrong year.

    Args:
        df: table with the columns ow_id, anno, wl_mbgl, lat and longi.
        orizzonte: how many years ahead we predict.

    Returns:
        New table with lag_1..lag_3, trend_1 (last yearly change),
        trend_3 (average yearly change of the last 2 years) and target_delta
        (change to predict: depth of this year minus lag_1).
    """
    out = df.copy()
    for k in range(1, ANNI_LAG + 1):
        prima = df[["ow_id", "anno", "wl_mbgl"]].copy()
        prima["anno"] = prima["anno"] + (orizzonte - 1) + k
        prima = prima.rename(columns={"wl_mbgl": f"lag_{k}"})
        out = out.merge(prima, on=["ow_id", "anno"], how="left")

    out["trend_1"] = out["lag_1"] - out["lag_2"]
    out["trend_3"] = (out["lag_1"] - out["lag_3"]) / 2
    out["target_delta"] = out["wl_mbgl"] - out["lag_1"]
    return out


def aggiungi_vicini(tab: pd.DataFrame) -> pd.DataFrame:
    """
    Adds what the other wells were doing at the same time.

    trend_vicini: average trend_3 of the other wells within RAGGIO_VICINI_KM.
    trend_regione: median trend_3 of all the wells.
    Both use only the lags, so they are known when the forecast is made.
    Wells close to each other share the same aquifer and the same pumping,
    so they tend to move together.

    Args:
        tab: output of aggiungi_lag (rows without lags are ignored).

    Returns:
        Same table with the columns trend_vicini and trend_regione.
    """
    tab = tab.dropna(subset=["trend_3"]).copy()
    tab["trend_regione"] = tab.groupby("anno")["trend_3"].transform("median")
    tab["trend_vicini"] = np.nan

    for _, g in tab.groupby("anno"):
        dist = distanze_km(g["lat"].to_numpy(), g["longi"].to_numpy())
        vicino = (dist < RAGGIO_VICINI_KM) & (dist > 0)
        quanti = vicino.sum(axis=1)
        somma = vicino @ g["trend_3"].to_numpy()
        tab.loc[g.index, "trend_vicini"] = np.where(quanti > 0, somma / np.maximum(quanti, 1), np.nan)

    # A well with no neighbours gets the trend of the whole region.
    tab["trend_vicini"] = tab["trend_vicini"].fillna(tab["trend_regione"])
    return tab


def costruisci_tabella(df: pd.DataFrame, orizzonte: int = 1) -> pd.DataFrame:
    """
    Builds the table used to train and test the models.

    Keeps only the rows that have the depth of the year and of all the 3
    last known years.

    Args:
        df: output of togli_duplicati.
        orizzonte: how many years ahead we predict.

    Returns:
        Training table sorted by well and year.
    """
    tab = aggiungi_vicini(aggiungi_lag(df, orizzonte))
    tab = tab.dropna(subset=FEATURES + ["wl_mbgl"])
    return tab.sort_values(["ow_id", "anno"]).reset_index(drop=True)


def ultimi_valori(df: pd.DataFrame) -> pd.DataFrame:
    """
    Builds the features for the API: the last 3 years of each well that is still measured.

    Wells that stopped being measured before the last year of the data are
    left out: a forecast from data of the 1980s would be meaningless.

    Args:
        df: output of togli_duplicati.

    Returns:
        One row per well, with ultimo_anno (last measured year) and the
        FEATURES columns.
    """
    ultimo_anno_dati = df["anno"].max()
    futuro = df[df["anno"] == ultimo_anno_dati][["ow_id", "lat", "longi"]].copy()
    futuro["anno"] = ultimo_anno_dati + 1
    futuro["wl_mbgl"] = np.nan

    con_lag = aggiungi_lag(pd.concat([df, futuro], ignore_index=True), orizzonte=1)
    con_lag = aggiungi_vicini(con_lag[con_lag["anno"] == ultimo_anno_dati + 1])
    con_lag = con_lag.dropna(subset=FEATURES)
    con_lag["ultimo_anno"] = ultimo_anno_dati
    return con_lag[["ow_id", "ultimo_anno"] + FEATURES].reset_index(drop=True)
