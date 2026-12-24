# Solo PvP analysis

This folder contains the solo-match parser, replay model, policy simulator,
and CSV exporter. The generated `matches.pkl`, JSON reports, and
`solo-battles-*.csv` exports stay local. Only load snapshots you generated
yourself from trusted logs.

From this folder, use the repository virtual environment to generate the snapshot
and reports. Replace the example log filename with your own:

```powershell
& '..\.venv\Scripts\python.exe' parse_log.py '..\logs\pvp-20261217-133157-743343-30420.log' matches.pkl
& '..\.venv\Scripts\python.exe' validate.py
& '..\.venv\Scripts\python.exe' classify.py
& '..\.venv\Scripts\python.exe' policies.py 400
& '..\.venv\Scripts\python.exe' summary.py
& '..\.venv\Scripts\python.exe' csv_export.py 'solo-battles-20261217-133157.csv' 'smart_volley opener + bank + crit gamble only at Focus 100'
```
