"""Local polling alarm presentation control; does not start or stop polling."""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from mb_market_data.polling_quiet import main

if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"POLLING ALERT CONTROL: {type(error).__name__}: {error}",file=sys.stderr)
        raise SystemExit(2)
