#!/bin/bash
export FRED_API_KEY=""

curl -s "https://api.stlouisfed.org/fred/series/observations?series_id=STLFSI4&api_key=${FRED_API_KEY}&file_type=json&sort_order=desc&limit=5" > /tmp/fsi.json
