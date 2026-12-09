"""Day-ahead energy forecasting per plug (milestone M4).

    features.py   model input built from a plug's last 24 h (shared by training and the edge)
    dataset.py    15-minute energy history of the simulated household, split by time
    evaluate.py   baselines (same time yesterday / last week) and error metrics
    predictor.py  runs the TFLite model with LiteRT, as the gateway will
    train.py      python -m forecasting.train: dataset -> LSTM -> TFLite -> comparison
"""
