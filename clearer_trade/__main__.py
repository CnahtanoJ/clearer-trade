'''Allow running `python -m clearer_trade ...`.'''

from .cli import main

if __name__ == '__main__':
    raise SystemExit(main())
