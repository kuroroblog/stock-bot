import os
import sys
import json
import requests
import yfinance as yf
import pandas as pd
import jpholiday
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")
STATE_FILE = "signal_state.json"

CANDIDATES = {
    "1570.T": "日経平均レバレッジETF (1570)",
    "1321.T": "日経225連動型上場投信 (1321)",
    "1306.T": "TOPIX連動型上場投信 (1306)",
}


def is_tse_closed(dt: datetime) -> bool:
    # 土日
    if dt.weekday() >= 5:
        return True
    # 日本の祝日
    if jpholiday.is_holiday(dt.date()):
        return True
    # 東証の年末年始休場（12/31〜1/3）
    if (dt.month == 12 and dt.day == 31) or (dt.month == 1 and dt.day in (1, 2, 3)):
        return True
    return False


def send_notify(text: str):
    print(text)
    if WEBHOOK_URL:
        res = requests.post(WEBHOOK_URL, json={"text": text}, timeout=10)
        print("Slack status:", res.status_code, res.text)
    else:
        print("Warning: WEBHOOK_URL is not set.")


def fetch_df(ticker: str, period: str = "60d") -> pd.DataFrame:
    df = yf.download(ticker, period=period, interval="1d", progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


def run_morning():
    sp500 = fetch_df("^GSPC", "10d")
    nasdaq = fetch_df("^IXIC", "10d")
    usdjpy = fetch_df("USDJPY=X", "10d")

    sp_ret = (sp500["Close"].iloc[-1] / sp500["Close"].iloc[-2]) - 1
    nq_ret = (nasdaq["Close"].iloc[-1] / nasdaq["Close"].iloc[-2]) - 1
    fx_ret = (usdjpy["Close"].iloc[-1] / usdjpy["Close"].iloc[-2]) - 1

    best_pick = None
    best_score = -1

    for ticker, name in CANDIDATES.items():
        df = fetch_df(ticker, "60d")
        close = df["Close"].iloc[-1]
        prev_close = df["Close"].iloc[-2]
        sma25 = df["Close"].rolling(25).mean().iloc[-1]

        jp_ret = (close / prev_close) - 1
        sma_diff = (close / sma25) - 1

        score = 0
        reasons = []

        if sma_diff > 0:
            score += 1
            reasons.append(f"25日移動平均線を上抜け（{sma_diff:+.2%}）")
        if sp_ret > 0.003 or nq_ret > 0.003:
            score += 1
            reasons.append(
                f"前夜の米国市場が上昇（S&P500 {sp_ret:+.2%} / NASDAQ {nq_ret:+.2%}）"
            )
        if -0.025 <= jp_ret <= 0.005:
            score += 1
            reasons.append(f"前日の日本市場に過熱感なし（{jp_ret:+.2%}）")
        if fx_ret > -0.005:
            score += 1
            reasons.append(f"ドル円が安定・円安方向（{fx_ret:+.2%}）")

        if score > best_score:
            best_score = score
            best_pick = {
                "ticker": ticker,
                "name": name,
                "score": score,
                "reasons": reasons,
            }

    today = datetime.now(JST).strftime("%Y-%m-%d")

    if best_pick and best_pick["score"] >= 3:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"date": today, **best_pick}, f, ensure_ascii=False)

        lines = [
            f"*【BUY】{best_pick['name']}*（{today}）",
            "・操作: *09:00 寄り成行で買えるだけ買い → 15:30 引け成行で全売り*",
            f"・分析根拠（スコア {best_pick['score']}/4）:",
        ] + [f"  - {r}" for r in best_pick["reasons"]]
        send_notify("\n".join(lines))
    else:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
        send_notify(
            f"*【見送り】本日は操作なし*（{today}）\n"
            f"・理由（最高スコア {best_score}/4）: S&P500 {sp_ret:+.2%} / NASDAQ {nq_ret:+.2%} / ドル円 {fx_ret:+.2%}"
        )


def run_evening(capital: float = 1_000_000):
    if not os.path.exists(STATE_FILE):
        print("本日のBUYシグナルがないため答え合わせをスキップします。")
        return

    with open(STATE_FILE, "r", encoding="utf-8") as f:
        signal = json.load(f)

    today = datetime.now(JST).strftime("%Y-%m-%d")
    if signal.get("date") != today:
        print("日付が一致しないため答え合わせをスキップします。")
        return

    df = fetch_df(signal["ticker"], "5d")
    row = df.iloc[-1]
    ret = (row["Close"] - row["Open"]) / row["Open"]
    pnl = (capital * 0.85) * ret

    send_notify(
        f"*【答え合わせ】{signal['name']}*（{today}）\n"
        f"・始値: {row['Open']:,.1f}円 → 終値: {row['Close']:,.1f}円（{ret:+.2%}）\n"
        f"・仮想損益（原資100万・余力85%換算）: *{pnl:+,.0f}円*"
    )
    os.remove(STATE_FILE)


if __name__ == "__main__":
    now = datetime.now(JST)

    if is_tse_closed(now):
        print(f"東証休場日のためスキップします: {now.strftime('%Y-%m-%d')}")
        sys.exit(0)

    mode = sys.argv[1] if len(sys.argv) > 1 else "morning"
    if mode == "morning":
        run_morning()
    elif mode == "evening":
        run_evening()
