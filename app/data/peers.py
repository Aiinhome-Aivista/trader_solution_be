"""Hand-maintained sector lists used to pick peers (approximate; there is no free constituents feed).
Mirrors the lists in the frontend's universes.ts for the US and India. Add a market by adding a suffix entry."""

_US = {
    "Technology": "AAPL MSFT NVDA AVGO ORCL CRM CSCO IBM ACN NOW UBER AMD QCOM TXN INTC AMAT MU LRCX KLAC ADI MRVL NXPI MCHP ON SNPS CDNS ADBE INTU PANW CRWD FTNT WDAY DDOG TEAM ADSK",
    "Communication": "GOOGL GOOG META NFLX TMUS CMCSA CHTR TTWO WBD VZ DIS T",
    "Consumer Cyclical": "AMZN TSLA HD MCD NKE LOW TGT BKNG ABNB MAR ORLY ROST SBUX LULU DASH",
    "Consumer Defensive": "WMT COST KO PG PEP MDLZ KDP KHC MNST",
    "Financials": "JPM V MA BAC WFC C GS MS AXP TRV BLK SCHW SPGI PYPL COIN BRK-B",
    "Healthcare": "UNH LLY JNJ MRK AMGN GILD VRTX REGN ISRG MRNA BIIB IDXX DXCM ABBV PFE TMO ABT DHR BMY MDT",
    "Energy": "XOM CVX COP SLB EOG FANG BKR",
    "Industrials": "CAT GE BA HON MMM ADP CTAS PCAR FAST CSX ODFL PAYX CPRT AXON UPS RTX LMT DE UNP",
    "Materials": "LIN SHW APD ECL",
    "Utilities": "NEE AEP EXC XEL CEG SO DUK",
    "Real Estate": "PLD AMT CSGP",
}
_IN = {
    "Financials": "HDFCBANK ICICIBANK SBIN KOTAKBANK AXISBANK BAJFINANCE BAJAJFINSV INDUSINDBK SHRIRAMFIN HDFCLIFE SBILIFE BANKBARODA PNB AUBANK FEDERALBNK IDFCFIRSTB",
    "Technology": "TCS INFY HCLTECH WIPRO TECHM PERSISTENT COFORGE MPHASIS OFSS NAUKRI",
    "Energy": "RELIANCE ONGC BPCL COALINDIA IOC GAIL",
    "Utilities": "NTPC POWERGRID TATAPOWER ADANIGREEN ADANIPOWER",
    "Consumer Defensive": "HINDUNILVR ITC NESTLEIND BRITANNIA TATACONSUM MARICO DABUR GODREJCP COLPAL",
    "Consumer Cyclical": "MARUTI BAJAJ-AUTO EICHERMOT HEROMOTOCO TITAN ASIANPAINT TRENT TVSMOTOR PAGEIND DMART INDIGO",
    "Healthcare": "SUNPHARMA DRREDDY CIPLA APOLLOHOSP AUROPHARMA LUPIN ALKEM TORNTPHARM",
    "Materials": "TATASTEEL JSWSTEEL HINDALCO ULTRACEMCO GRASIM VEDL PIDILITIND AMBUJACEM SHREECEM",
    "Industrials": "LT ADANIENT ADANIPORTS HAL BEL SIEMENS ABB CUMMINSIND HAVELLS BOSCHLTD VOLTAS",
    "Communication": "BHARTIARTL",
    "Real Estate": "DLF GODREJPROP",
}

# Yahoo sector names -> the labels used above
YAHOO_SECTOR = {
    "Technology": "Technology", "Communication Services": "Communication", "Consumer Cyclical": "Consumer Cyclical",
    "Consumer Defensive": "Consumer Defensive", "Financial Services": "Financials", "Healthcare": "Healthcare",
    "Energy": "Energy", "Industrials": "Industrials", "Basic Materials": "Materials", "Utilities": "Utilities",
    "Real Estate": "Real Estate",
}

_MARKETS = {"": _US, ".NS": _IN}


def market_of(symbol: str) -> str | None:
    """'' for plain US tickers, '.NS' for NSE, None for markets without peer lists."""
    if symbol.endswith(".NS"):
        return ".NS"
    return "" if "." not in symbol.replace("-", "") and not symbol.startswith("^") else None


def candidates(symbol: str, yahoo_sector: str | None) -> list[str]:
    mk = market_of(symbol)
    label = YAHOO_SECTOR.get(yahoo_sector or "")
    if mk is None or label is None:
        return []
    return [t + mk for t in _MARKETS[mk].get(label, "").split() if t + mk != symbol]
