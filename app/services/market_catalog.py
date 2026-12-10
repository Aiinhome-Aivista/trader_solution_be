"""Global instrument reference catalog for each asset class.

Only static reference attributes (country, category, issuer, currency pair, contract size,
underlying) live here. Prices, volumes, market caps, AUM, bids/asks, and expiries are
never fabricated and come from the live market-data provider.
"""

from dataclasses import dataclass

from app.schemas.market import AssetClass


@dataclass(frozen=True)
class InstrumentRef:
    symbol: str
    asset_class: AssetClass
    country: str | None = None
    exchange: str | None = None
    sector: str | None = None
    category: str | None = None
    issuer: str | None = None
    expense_ratio: float | None = None
    index_type: str | None = None
    base_currency: str | None = None
    quote_currency: str | None = None
    coin: str | None = None
    underlying: str | None = None
    contract_size: str | None = None


STOCKS: list[InstrumentRef] = [
    InstrumentRef("AAPL", "stocks", country="United States", exchange="NASDAQ", sector="Technology"),
    InstrumentRef("MSFT", "stocks", country="United States", exchange="NASDAQ", sector="Technology"),
    InstrumentRef("NVDA", "stocks", country="United States", exchange="NASDAQ", sector="Technology"),
    InstrumentRef("AVGO", "stocks", country="United States", exchange="NASDAQ", sector="Technology"),
    InstrumentRef("ORCL", "stocks", country="United States", exchange="NYSE", sector="Technology"),
    InstrumentRef("GOOGL", "stocks", country="United States", exchange="NASDAQ", sector="Communication"),
    InstrumentRef("META", "stocks", country="United States", exchange="NASDAQ", sector="Communication"),
    InstrumentRef("NFLX", "stocks", country="United States", exchange="NASDAQ", sector="Communication"),
    InstrumentRef("AMZN", "stocks", country="United States", exchange="NASDAQ", sector="Consumer Cyclical"),
    InstrumentRef("TSLA", "stocks", country="United States", exchange="NASDAQ", sector="Consumer Cyclical"),
    InstrumentRef("JPM", "stocks", country="United States", exchange="NYSE", sector="Financials"),
    InstrumentRef("V", "stocks", country="United States", exchange="NYSE", sector="Financials"),
    InstrumentRef("UNH", "stocks", country="United States", exchange="NYSE", sector="Healthcare"),
    InstrumentRef("XOM", "stocks", country="United States", exchange="NYSE", sector="Energy"),
    InstrumentRef("RELIANCE.NS", "stocks", country="India", exchange="NSE", sector="Energy"),
    InstrumentRef("TCS.NS", "stocks", country="India", exchange="NSE", sector="Technology"),
    InstrumentRef("HDFCBANK.NS", "stocks", country="India", exchange="NSE", sector="Financials"),
    InstrumentRef("INFY.NS", "stocks", country="India", exchange="NSE", sector="Technology"),
    InstrumentRef("ICICIBANK.NS", "stocks", country="India", exchange="NSE", sector="Financials"),
    InstrumentRef("SBIN.NS", "stocks", country="India", exchange="NSE", sector="Financials"),
]

ETFS: list[InstrumentRef] = [
    # US ETFs
    InstrumentRef(
        "SPY", "etfs", country="United States", exchange="NYSEArca", issuer="State Street", category="US Large Cap", expense_ratio=0.0945
    ),
    InstrumentRef(
        "IVV", "etfs", country="United States", exchange="NYSEArca", issuer="BlackRock", category="US Large Cap", expense_ratio=0.03
    ),
    InstrumentRef(
        "VOO", "etfs", country="United States", exchange="NYSEArca", issuer="Vanguard", category="US Large Cap", expense_ratio=0.03
    ),
    InstrumentRef(
        "QQQ", "etfs", country="United States", exchange="NASDAQ", issuer="Invesco", category="US Tech / Nasdaq-100", expense_ratio=0.20
    ),
    InstrumentRef(
        "VTI", "etfs", country="United States", exchange="NYSEArca", issuer="Vanguard", category="US Total Market", expense_ratio=0.03
    ),
    InstrumentRef(
        "IWM", "etfs", country="United States", exchange="NYSEArca", issuer="BlackRock", category="US Small Cap", expense_ratio=0.19
    ),
    InstrumentRef(
        "DIA", "etfs", country="United States", exchange="NYSEArca", issuer="State Street", category="US Blue Chip", expense_ratio=0.16
    ),
    InstrumentRef(
        "XLK", "etfs", country="United States", exchange="NYSEArca", issuer="State Street", category="Technology Sector", expense_ratio=0.09
    ),
    InstrumentRef(
        "XLF", "etfs", country="United States", exchange="NYSEArca", issuer="State Street", category="Financials Sector", expense_ratio=0.09
    ),
    InstrumentRef(
        "XLE", "etfs", country="United States", exchange="NYSEArca", issuer="State Street", category="Energy Sector", expense_ratio=0.09
    ),
    InstrumentRef(
        "XLV", "etfs", country="United States", exchange="NYSEArca", issuer="State Street", category="Healthcare Sector", expense_ratio=0.09
    ),
    InstrumentRef(
        "GLD",
        "etfs",
        country="United States",
        exchange="NYSEArca",
        issuer="State Street",
        category="Commodities · Gold",
        expense_ratio=0.40,
    ),
    InstrumentRef(
        "SLV", "etfs", country="United States", exchange="NYSEArca", issuer="BlackRock", category="Commodities · Silver", expense_ratio=0.50
    ),
    InstrumentRef(
        "TLT",
        "etfs",
        country="United States",
        exchange="NASDAQ",
        issuer="BlackRock",
        category="Fixed Income · Treasury",
        expense_ratio=0.15,
    ),
    InstrumentRef(
        "EEM", "etfs", country="Global", exchange="NYSEArca", issuer="BlackRock", category="Emerging Markets", expense_ratio=0.70
    ),
    InstrumentRef(
        "EFA", "etfs", country="Global", exchange="NYSEArca", issuer="BlackRock", category="International Developed", expense_ratio=0.32
    ),
    InstrumentRef(
        "ARKK",
        "etfs",
        country="United States",
        exchange="NYSEArca",
        issuer="ARK Invest",
        category="Thematic Innovation",
        expense_ratio=0.75,
    ),
    # India NSE ETFs
    InstrumentRef(
        "NIFTYBEES.NS", "etfs", country="India", exchange="NSE", issuer="Nippon India", category="India Large Cap", expense_ratio=0.04
    ),
    InstrumentRef(
        "BANKBEES.NS", "etfs", country="India", exchange="NSE", issuer="Nippon India", category="India Banking", expense_ratio=0.19
    ),
    InstrumentRef(
        "JUNIORBEES.NS", "etfs", country="India", exchange="NSE", issuer="Nippon India", category="India Next 50", expense_ratio=0.15
    ),
    InstrumentRef(
        "ITBEES.NS", "etfs", country="India", exchange="NSE", issuer="Nippon India", category="India IT Sector", expense_ratio=0.22
    ),
    InstrumentRef(
        "GOLDBEES.NS", "etfs", country="India", exchange="NSE", issuer="Nippon India", category="Commodities · Gold", expense_ratio=0.79
    ),
    InstrumentRef(
        "SETFNIF50.NS", "etfs", country="India", exchange="NSE", issuer="SBI Mutual Fund", category="India Large Cap", expense_ratio=0.04
    ),
    InstrumentRef("CPSEETF.NS", "etfs", country="India", exchange="NSE", issuer="Nippon India", category="India PSU", expense_ratio=0.07),
    # International
    InstrumentRef("EWJ", "etfs", country="Japan", exchange="NYSEArca", issuer="BlackRock", category="Japan Equity", expense_ratio=0.50),
    InstrumentRef("VGK", "etfs", country="Europe", exchange="NYSEArca", issuer="Vanguard", category="Europe Equity", expense_ratio=0.09),
]

INDICES: list[InstrumentRef] = [
    # United States
    InstrumentRef("^GSPC", "indices", country="United States", exchange="SNP", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^IXIC", "indices", country="United States", exchange="NASDAQ", sector="Technology", index_type="Composite"),
    InstrumentRef("^DJI", "indices", country="United States", exchange="DJI", sector="Broad Market", index_type="Price-Weighted"),
    InstrumentRef("^RUT", "indices", country="United States", exchange="Russell", sector="Broad Market", index_type="Small Cap"),
    InstrumentRef("^VIX", "indices", country="United States", exchange="CBOE", sector="Volatility", index_type="Volatility"),
    # India
    InstrumentRef("^NSEI", "indices", country="India", exchange="NSE", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^BSESN", "indices", country="India", exchange="BSE", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^NSEBANK", "indices", country="India", exchange="NSE", sector="Financials", index_type="Sector"),
    InstrumentRef("^CNXIT", "indices", country="India", exchange="NSE", sector="Technology", index_type="Sector"),
    # Europe
    InstrumentRef("^FTSE", "indices", country="United Kingdom", exchange="FTSE", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^GDAXI", "indices", country="Germany", exchange="XETRA", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^FCHI", "indices", country="France", exchange="Euronext", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^STOXX50E", "indices", country="Eurozone", exchange="STOXX", sector="Broad Market", index_type="Blue Chip"),
    InstrumentRef("^SSMI", "indices", country="Switzerland", exchange="SIX", sector="Broad Market", index_type="Large Cap"),
    # Asia-Pacific
    InstrumentRef("^N225", "indices", country="Japan", exchange="Nikkei", sector="Broad Market", index_type="Price-Weighted"),
    InstrumentRef("^HSI", "indices", country="Hong Kong", exchange="HKEX", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("000001.SS", "indices", country="China", exchange="SSE", sector="Broad Market", index_type="Composite"),
    InstrumentRef("^KS11", "indices", country="South Korea", exchange="KRX", sector="Broad Market", index_type="Composite"),
    InstrumentRef("^AXJO", "indices", country="Australia", exchange="ASX", sector="Broad Market", index_type="Large Cap"),
    InstrumentRef("^STI", "indices", country="Singapore", exchange="SGX", sector="Broad Market", index_type="Large Cap"),
]

FOREX: list[InstrumentRef] = [
    InstrumentRef("EURUSD=X", "forex", country="Global", exchange="CCY", base_currency="EUR", quote_currency="USD", category="Major"),
    InstrumentRef("GBPUSD=X", "forex", country="Global", exchange="CCY", base_currency="GBP", quote_currency="USD", category="Major"),
    InstrumentRef("USDJPY=X", "forex", country="Global", exchange="CCY", base_currency="USD", quote_currency="JPY", category="Major"),
    InstrumentRef("USDCHF=X", "forex", country="Global", exchange="CCY", base_currency="USD", quote_currency="CHF", category="Major"),
    InstrumentRef("AUDUSD=X", "forex", country="Global", exchange="CCY", base_currency="AUD", quote_currency="USD", category="Major"),
    InstrumentRef("USDCAD=X", "forex", country="Global", exchange="CCY", base_currency="USD", quote_currency="CAD", category="Major"),
    InstrumentRef("NZDUSD=X", "forex", country="Global", exchange="CCY", base_currency="NZD", quote_currency="USD", category="Major"),
    InstrumentRef("EURGBP=X", "forex", country="Europe", exchange="CCY", base_currency="EUR", quote_currency="GBP", category="Cross"),
    InstrumentRef("EURJPY=X", "forex", country="Global", exchange="CCY", base_currency="EUR", quote_currency="JPY", category="Cross"),
    InstrumentRef("GBPJPY=X", "forex", country="Global", exchange="CCY", base_currency="GBP", quote_currency="JPY", category="Cross"),
    InstrumentRef("USDINR=X", "forex", country="India", exchange="CCY", base_currency="USD", quote_currency="INR", category="INR Pair"),
    InstrumentRef("EURINR=X", "forex", country="India", exchange="CCY", base_currency="EUR", quote_currency="INR", category="INR Pair"),
    InstrumentRef("GBPINR=X", "forex", country="India", exchange="CCY", base_currency="GBP", quote_currency="INR", category="INR Pair"),
    InstrumentRef("JPYINR=X", "forex", country="India", exchange="CCY", base_currency="JPY", quote_currency="INR", category="INR Pair"),
    InstrumentRef("USDCNH=X", "forex", country="China", exchange="CCY", base_currency="USD", quote_currency="CNH", category="Emerging"),
    InstrumentRef("USDSGD=X", "forex", country="Singapore", exchange="CCY", base_currency="USD", quote_currency="SGD", category="Asia"),
]

CRYPTO: list[InstrumentRef] = [
    InstrumentRef("BTC-USD", "crypto", country="Global", exchange="CCC", coin="BTC", quote_currency="USD", category="Layer 1"),
    InstrumentRef("ETH-USD", "crypto", country="Global", exchange="CCC", coin="ETH", quote_currency="USD", category="Layer 1"),
    InstrumentRef("BNB-USD", "crypto", country="Global", exchange="CCC", coin="BNB", quote_currency="USD", category="Exchange / L1"),
    InstrumentRef("SOL-USD", "crypto", country="Global", exchange="CCC", coin="SOL", quote_currency="USD", category="Layer 1"),
    InstrumentRef("XRP-USD", "crypto", country="Global", exchange="CCC", coin="XRP", quote_currency="USD", category="Payments"),
    InstrumentRef("ADA-USD", "crypto", country="Global", exchange="CCC", coin="ADA", quote_currency="USD", category="Layer 1"),
    InstrumentRef("DOGE-USD", "crypto", country="Global", exchange="CCC", coin="DOGE", quote_currency="USD", category="Meme"),
    InstrumentRef("AVAX-USD", "crypto", country="Global", exchange="CCC", coin="AVAX", quote_currency="USD", category="Layer 1"),
    InstrumentRef("DOT-USD", "crypto", country="Global", exchange="CCC", coin="DOT", quote_currency="USD", category="Layer 0"),
    InstrumentRef("LINK-USD", "crypto", country="Global", exchange="CCC", coin="LINK", quote_currency="USD", category="Oracle"),
    InstrumentRef("LTC-USD", "crypto", country="Global", exchange="CCC", coin="LTC", quote_currency="USD", category="Payments"),
    InstrumentRef("BCH-USD", "crypto", country="Global", exchange="CCC", coin="BCH", quote_currency="USD", category="Payments"),
    InstrumentRef("UNI7083-USD", "crypto", country="Global", exchange="CCC", coin="UNI", quote_currency="USD", category="DeFi"),
    InstrumentRef("BTC-INR", "crypto", country="India", exchange="CCC", coin="BTC", quote_currency="INR", category="Layer 1"),
    InstrumentRef("ETH-INR", "crypto", country="India", exchange="CCC", coin="ETH", quote_currency="INR", category="Layer 1"),
]

FUTURES: list[InstrumentRef] = [
    InstrumentRef(
        "ES=F",
        "futures",
        country="United States",
        exchange="CME",
        underlying="S&P 500 E-mini",
        contract_size="$50 × Index",
        category="Equity Index",
    ),
    InstrumentRef(
        "NQ=F",
        "futures",
        country="United States",
        exchange="CME",
        underlying="Nasdaq 100 E-mini",
        contract_size="$20 × Index",
        category="Equity Index",
    ),
    InstrumentRef(
        "YM=F",
        "futures",
        country="United States",
        exchange="CBOT",
        underlying="Dow Jones E-mini",
        contract_size="$5 × Index",
        category="Equity Index",
    ),
    InstrumentRef(
        "RTY=F",
        "futures",
        country="United States",
        exchange="CME",
        underlying="Russell 2000 E-mini",
        contract_size="$50 × Index",
        category="Equity Index",
    ),
    InstrumentRef(
        "CL=F",
        "futures",
        country="United States",
        exchange="NYMEX",
        underlying="Crude Oil WTI",
        contract_size="1,000 barrels",
        category="Energy",
    ),
    InstrumentRef(
        "BZ=F", "futures", country="Global", exchange="ICE", underlying="Brent Crude Oil", contract_size="1,000 barrels", category="Energy"
    ),
    InstrumentRef(
        "NG=F",
        "futures",
        country="United States",
        exchange="NYMEX",
        underlying="Natural Gas",
        contract_size="10,000 MMBtu",
        category="Energy",
    ),
    InstrumentRef(
        "GC=F", "futures", country="United States", exchange="COMEX", underlying="Gold", contract_size="100 troy oz", category="Metals"
    ),
    InstrumentRef(
        "SI=F", "futures", country="United States", exchange="COMEX", underlying="Silver", contract_size="5,000 troy oz", category="Metals"
    ),
    InstrumentRef(
        "HG=F", "futures", country="United States", exchange="COMEX", underlying="Copper", contract_size="25,000 lbs", category="Metals"
    ),
    InstrumentRef(
        "PL=F", "futures", country="United States", exchange="NYMEX", underlying="Platinum", contract_size="50 troy oz", category="Metals"
    ),
    InstrumentRef(
        "ZC=F",
        "futures",
        country="United States",
        exchange="CBOT",
        underlying="Corn",
        contract_size="5,000 bushels",
        category="Agriculture",
    ),
    InstrumentRef(
        "ZW=F",
        "futures",
        country="United States",
        exchange="CBOT",
        underlying="Wheat",
        contract_size="5,000 bushels",
        category="Agriculture",
    ),
    InstrumentRef(
        "ZS=F",
        "futures",
        country="United States",
        exchange="CBOT",
        underlying="Soybeans",
        contract_size="5,000 bushels",
        category="Agriculture",
    ),
    InstrumentRef(
        "ZB=F",
        "futures",
        country="United States",
        exchange="CBOT",
        underlying="30-Year Treasury Bond",
        contract_size="$100,000 face",
        category="Rates",
    ),
    InstrumentRef(
        "ZN=F",
        "futures",
        country="United States",
        exchange="CBOT",
        underlying="10-Year Treasury Note",
        contract_size="$100,000 face",
        category="Rates",
    ),
]

OPTION_UNDERLYINGS: list[str] = [
    "AAPL",
    "MSFT",
    "NVDA",
    "TSLA",
    "AMZN",
    "GOOGL",
    "META",
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "AMD",
    "NFLX",
]

CATALOG_BY_CLASS: dict[AssetClass, list[InstrumentRef]] = {
    "stocks": STOCKS,
    "etfs": ETFS,
    "indices": INDICES,
    "forex": FOREX,
    "crypto": CRYPTO,
    "futures": FUTURES,
    "options": [],
}

ALL_REFS: dict[str, InstrumentRef] = {ref.symbol: ref for refs in CATALOG_BY_CLASS.values() for ref in refs}
