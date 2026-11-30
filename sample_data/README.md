# Sample data (synthetic)

Everything in this directory is invented by `scripts/make_sample_data.py`: the
companies, tickers, prices, fundamentals, news and the stub verdicts. None of it
describes a real company or market. Regenerate it with:

    python scripts/make_sample_data.py

`stub_verdicts.json` is read only by the stub analyst (`--analyst stub`). Its verdicts
are fixed text, not analysis: a stub run is recorded as model "stub" and the dashboard
marks every page of it "STUB ANALYST: not real AI output".
