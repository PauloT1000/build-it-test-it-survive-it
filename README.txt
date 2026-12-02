BUILD IT, TEST IT, SURVIVE IT - companion files
by JJ Paul

Put every file in your bot folder (the book uses C:\TradingBots\TrendBot).

  check_env.py       Chapter 2. Checks your .env file without showing your secrets.
  env_template.txt   Chapter 2. Open it, fill in your own details, then
                     in VS Code: File > Save As... and name it  .env  (dot env,
                     nothing before the dot, nothing after "env").
                     Never put your real key in any other file, chat or screenshot.
  requirements.txt   Chapter 2. Installs the four libraries in one go:
                       python -m pip install -r requirements.txt
  first_contact.py   Chapter 3. Logs in to the DEMO server and looks around.
                       python first_contact.py
                       python first_contact.py --trade   (one tiny demo trade)
  TrendBot.py        Chapters 4-7. The book edition (v5.2) with Standard settings.
                     Trades the US 500, UK 100, Germany 40 and GBP/USD.
                       python TrendBot.py backtest
                       python TrendBot.py
                       python TrendBot.py report
                       python TrendBot.py reset
  test_trendbot.py   Chapters 5 and 7. Checks TrendBot's sizing and its stop/target
                     fix against a pretend broker. Sends no orders, writes no files.
                       python test_trendbot.py
  market_scan.py     Chapter 5. Checks which markets suit TrendBot: spread against
                     the stop, then TrendBot's own backtest. Places no trades.
                       python market_scan.py

TrendBot makes its own files in the same folder the first time it runs:
  trend_v4_ledger.txt   its log
  trend_v4_state.json   what it remembers between runs
  HALT_TRADING.flag     only appears if the peak halt trips (Chapter 6)
market_scan.py makes one: market_scan_results.txt, a copy of what it prints.

Everything here talks to Capital.com's DEMO server only. Teaching code, not
financial advice and not a promise of profit. Test every safety switch
(Chapter 6) before you trust it, and read Chapter 11 before you think about live.
