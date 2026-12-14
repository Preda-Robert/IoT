"""Schedule suggestions for appliances that can wait (milestone M4, optimization part).

    tariff.py      time-of-use electricity price
    scheduler.py   from the day-ahead forecast: the cheapest start for each appliance that can wait
    experiment.py  python -m scheduling.experiment: cost and peak power with and without suggestions

Settings (tariff, power limit, which appliances can wait and how long): config/scheduling.json.
"""
