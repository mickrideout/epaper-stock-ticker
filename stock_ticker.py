#!/usr/bin/env python3
import argparse
import importlib
import json
import logging
import math
import os
import sys
import time
from datetime import datetime

import pandas as pd
import yfinance as yf
from PIL import Image, ImageDraw, ImageFont

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(BASE_DIR, 'e-Paper', 'RaspberryPi_JetsonNano', 'python', 'lib')
FONT_PATH = os.path.join(BASE_DIR, 'e-Paper', 'RaspberryPi_JetsonNano', 'python', 'pic', 'Font.ttc')

FSI_JSON_PATH = '/tmp/fsi.json'

if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)


def fit_font(text, max_width, max_height, font_path, start_size=300):
    size = start_size
    while size > 8:
        font = ImageFont.truetype(font_path, size)
        bbox = font.getbbox(text)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        if w <= max_width and h <= max_height:
            return font, w, h
        size -= 4
    font = ImageFont.truetype(font_path, 8)
    bbox = font.getbbox(text)
    return font, bbox[2] - bbox[0], bbox[3] - bbox[1]


def get_daily_change(symbol):
    ticker = yf.Ticker(symbol)

    # 1) Prefer fast_info (real-time lastPrice/previousClose) — handles
    # thin-history ETFs like SGLP.L where history returns only 1 row.
    try:
        fi = ticker.fast_info
        last = fi.get('lastPrice')
        prev = fi.get('previousClose')
        if prev is None or (isinstance(prev, float) and pd.isna(prev)):
            prev = fi.get('regularMarketPreviousClose')
        if last is not None and prev is not None and not pd.isna(last) and not pd.isna(prev):
            last_f = float(last)
            prev_f = float(prev)
            if prev_f != 0 and last_f != 0:
                change = last_f - prev_f
                pct = (change / prev_f) * 100
                return last_f, change, pct
    except Exception as e:
        logger.debug("fast_info failed for %s: %s", symbol, e)

    # 2) Fallback to history (10d covers weekends/long holidays)
    # Note: raise_errors is deprecated in yfinance >=1.7 — removed.
    try:
        hist = ticker.history(period='10d', auto_adjust=False)
    except Exception as e:
        logger.error("Error fetching history for %s: %s", symbol, e)
        return None, None, None
    if hist.empty:
        logger.warning("No history returned for %s — empty dataframe (API failure or invalid symbol)", symbol)
        return None, None, None
    # yfinance can return a NaN Close for the most recent unsettled bar
    if 'Close' in hist.columns:
        n_before = len(hist)
        hist = hist.dropna(subset=['Close'])
        if len(hist) != n_before:
            logger.info("Dropped %d NaN Close row(s) for %s", n_before - len(hist), symbol)
    if hist.empty:
        logger.warning("No valid Close data for %s after dropping NaNs", symbol)
        return None, None, None
    if len(hist) < 2:
        logger.warning("Insufficient history for %s: only %d valid trading day(s) returned", symbol, len(hist))
        return None, None, None
    prev_close = hist['Close'].iloc[-2]
    last_close = hist['Close'].iloc[-1]
    change = last_close - prev_close
    pct = (change / prev_close) * 100 if prev_close != 0 else 0
    return last_close, change, pct


def read_fsi():
    if not os.path.isfile(FSI_JSON_PATH):
        logger.info("FSI file %s not available", FSI_JSON_PATH)
        return None
    try:
        with open(FSI_JSON_PATH, encoding='utf-8') as f:
            data = json.load(f)
        observations = data.get('observations') if isinstance(data, dict) else None
        if not isinstance(observations, list) or not observations:
            error_msg = data.get('error_message') if isinstance(data, dict) else None
            if error_msg:
                logger.warning("FSI file %s has no observations: %s", FSI_JSON_PATH, error_msg)
            else:
                logger.warning("FSI file %s has no observations", FSI_JSON_PATH)
            return None
        entries = sorted(
            (obs for obs in observations if isinstance(obs, dict)),
            key=lambda obs: str(obs.get('date', '')),
            reverse=True,
        )
        for obs in entries:
            raw = obs.get('value')
            if raw is None:
                continue
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val):
                return val
        logger.warning("No valid FSI observation found in %s", FSI_JSON_PATH)
        return None
    except Exception as e:
        logger.error("Error reading FSI from %s: %s", FSI_JSON_PATH, e)
        return None


def build_images(epd, symbol, last_price, change, pct, updated, fsi=None):
    width = epd.width
    height = epd.height

    black_img = Image.new('1', (width, height), 255)
    red_img = Image.new('1', (width, height), 255)

    draw_black = ImageDraw.Draw(black_img)

    upper_height = int(height * 0.55)
    lower_height = height - upper_height

    padding = 20

    if symbol.upper().endswith('.L'):
        currency = '£'
    elif symbol.upper().endswith('.AX'):
        currency = 'A$'
    else:
        currency = '$'
    change_text = f'{currency}{last_price:.2f}  {pct:+.2f}%'
    if fsi is not None:
        change_text += f'  FSI:{fsi:.2f}'

    change_font, cw, ch = fit_font(
        change_text,
        width - padding * 2,
        lower_height - padding * 2,
        FONT_PATH,
    )

    change_x = (width - cw) // 2
    change_y = upper_height + (lower_height - ch) // 2

    # Update timestamp line above the ticker, at the bottom line's font size
    updated_text = updated.strftime('%Y-%m-%d %H:%M')
    updated_font = change_font
    ubox = updated_font.getbbox(updated_text)
    uw = ubox[2] - ubox[0]
    uh = ubox[3] - ubox[1]
    updated_x = (width - uw) // 2 - ubox[0]
    updated_y = padding - ubox[1]
    header_height = padding + uh

    ticker_font, tw, th = fit_font(
        symbol,
        width - padding * 2,
        upper_height - header_height - padding * 2,
        FONT_PATH,
    )
    ticker_x = (width - tw) // 2
    ticker_y = header_height + (upper_height - header_height - th) // 2

    target = ImageDraw.Draw(red_img) if change < 0 else draw_black
    target.text((updated_x, updated_y), updated_text, font=updated_font, fill=0)
    target.text((ticker_x, ticker_y), symbol, font=ticker_font, fill=0)
    target.text((change_x, change_y), change_text, font=change_font, fill=0)

    return black_img, red_img


def display_ticker(epd, symbol):
    logger.info("Fetching data for %s", symbol)
    last_price, change, pct = get_daily_change(symbol)
    updated = datetime.now()

    if last_price is None:
        logger.error("Could not fetch data for %s, skipping", symbol)
        return

    logger.info("%s  last=%.2f  change=%+.2f  pct=%+.2f%%", symbol, last_price, change, pct)

    fsi = read_fsi()
    black_img, red_img = build_images(epd, symbol, last_price, change, pct, updated, fsi)

    logger.info("Initialising display for %s", symbol)
    epd.init()
    epd.display(epd.getbuffer(black_img), epd.getbuffer(red_img))
    epd.sleep()
    logger.info("Display updated for %s", symbol)


def parse_args():
    parser = argparse.ArgumentParser(description='E-paper stock ticker display')
    parser.add_argument(
        '--tickers',
        required=True,
        help='Comma-separated list of ticker symbols, e.g. AAPL,GOOG,TSLA',
    )
    parser.add_argument(
        '--duration',
        type=float,
        default=5.0,
        help='Minutes to display each ticker (default: 5)',
    )
    parser.add_argument(
        '--driver',
        required=True,
        help='Waveshare EPD driver module name, e.g. epd7in5b_V2',
    )
    return parser.parse_args()


def main():
    args = parse_args()
    tickers = [t.strip().upper() for t in args.tickers.split(',') if t.strip()]
    duration_seconds = args.duration * 60

    logger.info("Loading driver: waveshare_epd.%s", args.driver)
    epd_module = importlib.import_module(f'waveshare_epd.{args.driver}')
    epd = epd_module.EPD()

    logger.info("Tickers: %s  Duration: %.1f min each", tickers, args.duration)

    try:
        while True:
            for symbol in tickers:
                try:
                    display_ticker(epd, symbol)
                except Exception as e:
                    logger.error("Unexpected error displaying %s: %s", symbol, e)
                logger.info("Sleeping for %.1f minutes before next ticker", args.duration)
                time.sleep(duration_seconds)
    except KeyboardInterrupt:
        logger.info("Interrupted — putting display to sleep")
        try:
            epd.init()
            epd.sleep()
        except Exception:
            pass
        sys.exit(0)


if __name__ == '__main__':
    main()
