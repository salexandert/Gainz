"""Generate 1,700 synthetic source events for repeatable browser import QA."""
import argparse
import csv
import datetime
from pathlib import Path


def write_csv(path, headers, rows):
    with path.open('w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(headers)
        writer.writerows(rows)


def create_sources(folder):
    folder.mkdir(parents=True, exist_ok=True)
    raw_headers = ['Timestamp', 'Transaction Type', 'Transaction ID', 'Asset Acquired',
                   'Quantity Acquired (Bought, Received, etc)', 'Cost Basis (incl. fees and/or spread) (USD)',
                   'Asset Disposed (Sold, Sent, etc)', 'Quantity Disposed',
                   'Proceeds (excl. fees and/or spread) (USD)', 'Notes']
    start = datetime.datetime(2024, 1, 1, 9)
    raw = [[(start + datetime.timedelta(seconds=index)).strftime('%Y-%m-%d %H:%M:%S UTC'),
            'Buy', f'synthetic-buy-{index}', 'BTC', '.0001', '4', 'USD', '4', '0', 'Synthetic purchase']
           for index in range(1693)]
    raw.extend([
        ['2024-02-01 10:00:04 UTC', 'Send', 'synthetic-send', '', '', '', 'BTC', '.05', '2500', 'Synthetic withdrawal, ownership unconfirmed'],
        ['2024-03-01 10:00:00 UTC', 'Incoming', 'synthetic-incoming', 'ETH', '.25', '0', '', '', '', 'Synthetic unknown origin'],
        ['2024-04-01 10:00:00 UTC', 'Sell', 'synthetic-sale', 'USD', '3000', '0', 'BTC', '.05', '3000', 'Synthetic actual sale'],
        ['2024-05-01 10:00:00 UTC', 'Buy', 'synthetic-missing-value', 'LTC', '.1', '0', '', '', '', 'Synthetic missing source cost'],
    ])
    write_csv(folder / 'synthetic_coinbase_raw.csv', raw_headers, raw)
    write_csv(folder / 'synthetic_cash_app.csv',
              ['Transaction ID', 'Date', 'Transaction Type', 'Asset Type', 'Asset Amount', 'Asset Price', 'Amount', 'Fee', 'Net Amount'], [
                  ['synthetic-distinct-a', '2024-01-02 12:00:00 UTC', 'Bitcoin Buy', 'BTC', '.00811111', '12000', '-97.74', '-2.26', '-100'],
                  ['synthetic-distinct-b', '2024-01-02 12:00:37 UTC', 'Bitcoin Buy', 'BTC', '.00811120', '12000', '-97.75', '-2.25', '-100'],
              ])
    write_csv(folder / 'synthetic_ledger.csv',
              ['Operation Date', 'Currency Ticker', 'Operation Type', 'Operation Amount', 'Operation Fees', 'Operation Hash'],
              [['2024-02-01 10:00:00 UTC', 'BTC', 'IN', '.05', '0', 'synthetic-wallet-receive']])
    return folder


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output_dir', type=Path)
    args = parser.parse_args()
    print(create_sources(args.output_dir))
