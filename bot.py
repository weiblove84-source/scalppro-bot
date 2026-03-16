import requests
import time
import json
from datetime import datetime, timezone, timedelta

# -- KEYS --
TWELVE_KEY = '3b3a0a73c80a4c24ab9b4cf240569885'
AV_KEY     = '5BIGCI7BMP1UWFPP'
TG_TOKEN   = '7800318327:AAH_LHxADQ1_rEbbTmHTjMMX4gnoBeHzVYY'
TG_CHAT    = '6307073476'

# -- STATE --
confirm_buy  = 0
confirm_sell = 0
last_signal_dir = None
last_tg_signal  = None
last_tg_time    = 0

# Gaza = UTC+2
GAZA_TZ = timezone(timedelta(hours=2))

def get_time_gaza():
    return datetime.now(GAZA_TZ)

def is_trading_session():
    now  = datetime.now(timezone.utc)
    utcH = now.hour
    utcM = now.minute
    mins = utcH * 60 + utcM
    london_start, london_end = 8*60, 17*60
    ny_start,     ny_end     = 13*60, 22*60
    return (mins >= london_start and mins < london_end) or \
           (mins >= ny_start     and mins < ny_end)

def fetch_candles(interval, outputsize):
    url = (f'https://api.twelvedata.com/time_series'
           f'?symbol=XAU/USD&interval={interval}'
           f'&outputsize={outputsize}&apikey={TWELVE_KEY}')
    r = requests.get(url, timeout=15)
    d = r.json()
    if d.get('status') == 'error' or 'values' not in d:
        raise Exception(d.get('message', 'API error ' + interval))
    return list(reversed(d['values']))

def calc_ma(closes, period):
    if len(closes) < period:
        return closes[-1]
    return sum(closes[-period:]) / period

def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50
    gains = losses = 0
    for i in range(len(closes)-period, len(closes)):
        d = closes[i] - closes[i-1]
        if d > 0: gains += d
        else:     losses += abs(d)
    avg_g = gains / period
    avg_l = losses / period
    if avg_l == 0: return 100
    return round(100 - (100 / (1 + avg_g / avg_l)))

def calc_atr(data, period=14):
    trs = []
    for i in range(1, len(data)):
        h  = float(data[i]['high'])
        l  = float(data[i]['low'])
        pc = float(data[i-1]['close'])
        trs.append(max(h-l, abs(h-pc), abs(l-pc)))
    if len(trs) < period:
        return 0
    return sum(trs[-period:]) / period

def calc_adx(data, period=14):
    if len(data) < period * 2:
        return 0
    plus_dm, minus_dm, tr = [], [], []
    for i in range(1, len(data)):
        h  = float(data[i]['high']);  l  = float(data[i]['low'])
        ph = float(data[i-1]['high']); pl = float(data[i-1]['low']); pc = float(data[i-1]['close'])
        up = h - ph; dn = pl - l
        plus_dm.append(up if up > dn and up > 0 else 0)
        minus_dm.append(dn if dn > up and dn > 0 else 0)
        tr.append(max(h-l, abs(h-pc), abs(l-pc)))
    atr14 = sum(tr[-period:]) / period
    if atr14 == 0: return 0
    pdi = (sum(plus_dm[-period:])  / period / atr14) * 100
    mdi = (sum(minus_dm[-period:]) / period / atr14) * 100
    return round(abs(pdi - mdi) / (pdi + mdi) * 100) if (pdi + mdi) > 0 else 0

def detect_rsi_divergence(closes):
    if len(closes) < 25:
        return None
    recent_rsi = calc_rsi(closes[-15:], 14)
    older_rsi  = calc_rsi(closes[-25:-10], 14)
    price_up   = closes[-1] > closes[-11]
    rsi_up     = recent_rsi > older_rsi
    if price_up and not rsi_up and recent_rsi > 55: return 'bearish'
    if not price_up and rsi_up and recent_rsi < 45: return 'bullish'
    return None

def analyze_smc(data):
    closes = [float(d['close']) for d in data]
    highs  = [float(d['high'])  for d in data]
    lows   = [float(d['low'])   for d in data]
    n = len(closes)
    close = closes[-1]
    recent_high = max(highs[-15:])
    recent_low  = min(lows[-15:])
    sweep_high  = highs[-1] > recent_high * 1.002 and closes[-1] < recent_high
    sweep_low   = lows[-1]  < recent_low  * 0.998 and closes[-1] > recent_low
    prev5_high  = max(highs[-6:-1])
    prev5_low   = min(lows[-6:-1])
    bos = 'bullish' if close > prev5_high else 'bearish' if close < prev5_low else None
    return { 'sweep_high': sweep_high, 'sweep_low': sweep_low, 'bos': bos }

def analyze_elliott(data):
    closes = [float(d['close']) for d in data]
    n = len(closes)
    third = n // 3
    return closes[-1] > closes[-third]  # True = bullish

def send_telegram(msg):
    url  = f'https://api.telegram.org/bot{TG_TOKEN}/sendMessage'
    data = { 'chat_id': TG_CHAT, 'text': msg }
    try:
        r = requests.post(url, json=data, timeout=10)
        return r.json().get('ok', False)
    except:
        return False

def get_eco_warning():
    try:
        url = f'https://www.alphavantage.co/query?function=NEWS_SENTIMENT&topics=economy_monetary&sort=LATEST&limit=5&apikey={AV_KEY}'
        r   = requests.get(url, timeout=10)
        d   = r.json()
        if d and 'feed' in d and len(d['feed']) > 0:
            item = d['feed'][0]
            score = abs(float(item.get('overall_sentiment_score', 0)))
            if score > 0.3:
                return item.get('title', '')[:60]
    except:
        pass
    return None

def run_analysis():
    global confirm_buy, confirm_sell, last_signal_dir, last_tg_signal, last_tg_time

    print(f'[{get_time_gaza().strftime("%H:%M:%S")}] جاري التحليل...')

    # Fetch data
    h4  = fetch_candles('4h',  100)
    time.sleep(1)
    h1  = fetch_candles('1h',  200)
    time.sleep(1)
    m15 = fetch_candles('15min', 100)

    closes_h4  = [float(d['close']) for d in h4]
    closes_h1  = [float(d['close']) for d in h1]
    closes_m15 = [float(d['close']) for d in m15]
    close = closes_h1[-1]

    # Timeframe direction
    h4_bull  = closes_h4[-1]  > calc_ma(closes_h4,  20)
    h1_bull  = closes_h1[-1]  > calc_ma(closes_h1,  20)
    m15_bull = closes_m15[-1] > calc_ma(closes_m15, 20)

    # Indicators
    rsi     = calc_rsi(closes_h1, 14)
    atr     = calc_atr(h1, 14)
    adx     = calc_adx(h1, 14)
    rsi_div = detect_rsi_divergence(closes_h1)
    smc     = analyze_smc(h1)
    elliott_bull = analyze_elliott(h1)

    # Session check
    in_session = is_trading_session()

    # ATR threshold
    avg_price = sum(closes_h1[-50:]) / 50
    atr_strong = atr > avg_price * 0.002
    adx_strong = adx >= 25

    # Scoring
    buy_score = sell_score = 0

    # 1. Alignment (max 3)
    buy_align  = sum([h4_bull, h1_bull, m15_bull])
    sell_align = 3 - buy_align
    buy_score  += buy_align
    sell_score += sell_align

    # 2. SMC (max 2)
    if smc['sweep_low']:  buy_score  += 2
    if smc['sweep_high']: sell_score += 2
    if smc['bos'] == 'bullish': buy_score  = min(buy_score+1,  buy_score+1)
    if smc['bos'] == 'bearish': sell_score = min(sell_score+1, sell_score+1)

    # 3. RSI Divergence (max 2)
    if rsi_div == 'bullish': buy_score  += 2
    if rsi_div == 'bearish': sell_score += 2
    if rsi <= 30: buy_score  += 1
    if rsi >= 70: sell_score += 1

    # 4. ATR (max 2)
    if atr_strong: buy_score += 2; sell_score += 2

    # 5. ADX (max 1)
    if adx_strong: buy_score += 1; sell_score += 1

    # 6. Session (max 1)
    if in_session: buy_score += 1; sell_score += 1

    # 7. Elliott (max 1)
    if elliott_bull: buy_score  += 1
    else:            sell_score += 1

    buy_score  = min(buy_score,  12)
    sell_score = min(sell_score, 12)

    buy_conf  = 'عالي' if buy_score  >= 8 else 'متوسط' if buy_score  >= 5 else 'منخفض'
    sell_conf = 'عالي' if sell_score >= 8 else 'متوسط' if sell_score >= 5 else 'منخفض'

    print(f'  Score: BUY={buy_score}/12  SELL={sell_score}/12  ATR={atr:.2f}  ADX={adx}  Session={in_session}')

    # Dynamic SL/TP
    atr_mult = max(atr, 5)
    buy_sl = round(close - atr_mult * 1.5, 2)
    buy_t1 = round(close + atr_mult * 2.0, 2)
    buy_t2 = round(close + atr_mult * 3.5, 2)
    sell_sl = round(close + atr_mult * 1.5, 2)
    sell_t1 = round(close - atr_mult * 2.0, 2)
    sell_t2 = round(close - atr_mult * 3.5, 2)

    # Confirmation logic
    all_bull = h4_bull and h1_bull and m15_bull
    all_bear = not h4_bull and not h1_bull and not m15_bull

    if buy_score >= 8 and all_bull and in_session and atr_strong:
        if last_signal_dir != 'buy': confirm_buy = 0; last_signal_dir = 'buy'
        confirm_buy = min(confirm_buy + 1, 2)
        confirm_sell = 0
    elif sell_score >= 8 and all_bear and in_session and atr_strong:
        if last_signal_dir != 'sell': confirm_sell = 0; last_signal_dir = 'sell'
        confirm_sell = min(confirm_sell + 1, 2)
        confirm_buy = 0
    else:
        confirm_buy  = max(confirm_buy  - 1, 0)
        confirm_sell = max(confirm_sell - 1, 0)

    print(f'  Confirm: BUY={confirm_buy}/2  SELL={confirm_sell}/2')

    # Fire signal
    now_ts = time.time()
    expiry = (get_time_gaza() + timedelta(minutes=15)).strftime('%H:%M')
    eco    = get_eco_warning()
    eco_note = f'\n\nتحذير اقتصادي:\n{eco}\nتاثير: عالي - قلل حجم الصفقة' if eco else ''

    if confirm_buy >= 2 and buy_score >= 8:
        sig_key = f'buy-{round(close)}'
        if sig_key != last_tg_signal or now_ts - last_tg_time > 300:
            msg = (f'[BUY] اشارة شراء - XAU/USD\n\n'
                   f'السعر: {close:.2f}\n'
                   f'الدخول: {close:.2f}\n'
                   f'Stop Loss: {buy_sl}\n'
                   f'Target 1: {buy_t1}\n'
                   f'Target 2: {buy_t2}\n'
                   f'R:R: 1:2\n'
                   f'الثقة: {buy_conf} ({buy_score}/12)\n'
                   f'صالحة حتى: {expiry}'
                   f'{eco_note}\n\n'
                   f'ScalpPro v5 - H4+H1+M15+ATR+ADX')
            if send_telegram(msg):
                print(f'  [SENT] BUY signal at {close}')
                last_tg_signal = sig_key
                last_tg_time   = now_ts
            confirm_buy = 0

    elif confirm_sell >= 2 and sell_score >= 8:
        sig_key = f'sell-{round(close)}'
        if sig_key != last_tg_signal or now_ts - last_tg_time > 300:
            msg = (f'[SELL] اشارة بيع - XAU/USD\n\n'
                   f'السعر: {close:.2f}\n'
                   f'الدخول: {close:.2f}\n'
                   f'Stop Loss: {sell_sl}\n'
                   f'Target 1: {sell_t1}\n'
                   f'Target 2: {sell_t2}\n'
                   f'R:R: 1:2\n'
                   f'الثقة: {sell_conf} ({sell_score}/12)\n'
                   f'صالحة حتى: {expiry}'
                   f'{eco_note}\n\n'
                   f'ScalpPro v5 - H4+H1+M15+ATR+ADX')
            if send_telegram(msg):
                print(f'  [SENT] SELL signal at {close}')
                last_tg_signal = sig_key
                last_tg_time   = now_ts
            confirm_sell = 0

def main():
    print('ScalpPro v5 Bot Started')
    send_telegram('ScalpPro v5 Bot Started\nالبوت نشط - يراقب XAU/USD')
    while True:
        try:
            run_analysis()
        except Exception as e:
            print(f'Error: {e}')
        time.sleep(60)

if __name__ == '__main__':
    main()
