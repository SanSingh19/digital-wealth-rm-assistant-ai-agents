"""
models.py  –  SQLAlchemy ORM for the Finance Pipeline

Entity hierarchy
────────────────
NewsArticle  →  MarketEvent  →  Trend  →  Theme
                                            └→  SectorTag (sector + sentiment)

Client / Portfolio side
────────────────────────
Client → Account → Portfolio → Holding → Security → SectorMaster
"""

from datetime import datetime
from sqlalchemy import (
    create_engine, Column, String, Integer, Float,
    DateTime, Text, ForeignKey, Boolean, Enum, UniqueConstraint, Date, Time
)
from sqlalchemy.types import JSON
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
import enum

Base = declarative_base()


# ═══════════════════════════════════════════════
#  ENUMERATIONS
# ═══════════════════════════════════════════════

class SentimentEnum(str, enum.Enum):
    POSITIVE = "Positive"
    NEGATIVE = "Negative"
    NEUTRAL  = "Neutral"
    MIXED    = "Mixed"

class TrendDirectionEnum(str, enum.Enum):
    BULLISH  = "Bullish"
    BEARISH  = "Bearish"
    SIDEWAYS = "Sideways"
    UNKNOWN  = "Unknown"

class AccountTypeEnum(str, enum.Enum):
    INDIVIDUAL  = "Individual"
    JOINT       = "Joint"
    RETIREMENT  = "Retirement"
    CORPORATE   = "Corporate"


# ═══════════════════════════════════════════════
#  NEWS / MARKET INTELLIGENCE
# ═══════════════════════════════════════════════

class NewsArticle(Base):
    """Raw ingested article from RSS feed."""
    __tablename__ = "news_articles"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    guid          = Column(String(512), unique=True, nullable=False)   # RSS guid / link hash
    source_name   = Column(String(128))                                # e.g. "Yahoo Finance"
    title         = Column(String(512), nullable=False)
    summary       = Column(Text)
    full_text     = Column(Text)                                       # scraped via newspaper3k
    url           = Column(String(1024))
    published_at  = Column(DateTime)
    ingested_at   = Column(DateTime, default=datetime.utcnow)
    raw_file_path = Column(String(512))                                # path to saved JSON file
    is_processed  = Column(Boolean, default=False)

    # ── relationships ─────────────────────────
    market_events = relationship("MarketEvent", back_populates="article",
                                 cascade="all, delete-orphan")

    def __repr__(self):
        return f"<NewsArticle id={self.id} title='{self.title[:50]}...'>"


class MarketEvent(Base):
    """
    AI-extracted discrete market event from an article.
    One article can yield multiple events.
    e.g. "Fed raises rates by 25bps", "NVDA beats earnings"
    """
    __tablename__ = "market_events"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    article_id     = Column(Integer, ForeignKey("news_articles.id"), nullable=False)
    event_text     = Column(Text, nullable=False)      # short event description
    event_type     = Column(String(64))                # EARNINGS / MACRO / M&A / REGULATORY etc.
    entities       = Column(Text)                      # JSON: companies, tickers mentioned
    extracted_at   = Column(DateTime, default=datetime.utcnow)

    # ── relationships ─────────────────────────
    article        = relationship("NewsArticle", back_populates="market_events")
    trend_links    = relationship("MarketEventTrend", back_populates="market_event",
                                  cascade="all, delete-orphan")

    def __repr__(self):
        return f"<MarketEvent id={self.id} type={self.event_type}>"


class Trend(Base):
    """
    A named trend that groups related market events.
    e.g. "AI Chip Supply Squeeze", "Rising Interest Rate Environment"
    """
    __tablename__ = "trends"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    name           = Column(String(256), nullable=False)
    description    = Column(Text)
    direction      = Column(Enum(TrendDirectionEnum), default=TrendDirectionEnum.UNKNOWN)
    first_seen_at  = Column(DateTime, default=datetime.utcnow)
    last_updated   = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # ── relationships ─────────────────────────
    event_links    = relationship("MarketEventTrend", back_populates="trend",
                                  cascade="all, delete-orphan")
    theme_links    = relationship("TrendTheme", back_populates="trend",
                                  cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Trend id={self.id} name='{self.name}'>"


class MarketEventTrend(Base):
    """Many-to-many: MarketEvent ↔ Trend."""
    __tablename__ = "market_event_trends"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    market_event_id= Column(Integer, ForeignKey("market_events.id"), nullable=False)
    trend_id       = Column(Integer, ForeignKey("trends.id"), nullable=False)
    relevance_score= Column(Float, default=1.0)       # 0-1 AI confidence

    market_event   = relationship("MarketEvent", back_populates="trend_links")
    trend          = relationship("Trend",        back_populates="event_links")

    __table_args__ = (
        UniqueConstraint("market_event_id", "trend_id", name="uq_event_trend"),
    )


class Theme(Base):
    """
    High-level investment theme grouping multiple trends.
    e.g. "AI Revolution", "Energy Transition", "Deglobalization"
    """
    __tablename__ = "themes"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    name           = Column(String(256), nullable=False, unique=True)
    category = Column(String(256), nullable=True)
    description    = Column(Text)
    classification_guidance = Column(Text, nullable=True)
    created_at     = Column(DateTime, default=datetime.utcnow)
    last_updated   = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # ── relationships ─────────────────────────
    trend_links    = relationship("TrendTheme", back_populates="theme",
                                  cascade="all, delete-orphan")
    sector_tags    = relationship("SectorTag", back_populates="theme",
                                  cascade="all, delete-orphan")
    client_matches = relationship(
        "ClientThemeMatch",
        back_populates="theme"
    )

    def __repr__(self):
        return f"<Theme id={self.id} name='{self.name}'>"


class TrendTheme(Base):
    """Many-to-many: Trend ↔ Theme."""
    __tablename__ = "trend_themes"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    trend_id       = Column(Integer, ForeignKey("trends.id"), nullable=False)
    theme_id       = Column(Integer, ForeignKey("themes.id"), nullable=False)
    weight         = Column(Float, default=1.0)

    trend          = relationship("Trend", back_populates="theme_links")
    theme          = relationship("Theme", back_populates="trend_links")

    __table_args__ = (
        UniqueConstraint("trend_id", "theme_id", name="uq_trend_theme"),
    )


class SectorTag(Base):
    """
    Sector + sentiment tagged to a Theme.
    e.g.  Theme: 'AI Revolution' → sector: 'Semiconductors', sentiment: Positive
    """
    __tablename__ = "sector_tags"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    theme_id       = Column(Integer, ForeignKey("themes.id"), nullable=False)
    sector_name    = Column(String(128), nullable=False)   # maps to SectorMaster
    sentiment      = Column(Enum(SentimentEnum), nullable=False)
    confidence     = Column(Float, default=1.0)            # AI confidence 0-1
    rationale      = Column(Text)                          # AI explanation
    tagged_at      = Column(DateTime, default=datetime.utcnow)

    theme          = relationship("Theme", back_populates="sector_tags")

    def __repr__(self):
        return (f"<SectorTag theme_id={self.theme_id} "
                f"sector='{self.sector_name}' sentiment={self.sentiment}>")


# ═══════════════════════════════════════════════
#  CLIENT / PORTFOLIO DOMAIN
# ═══════════════════════════════════════════════

class SectorMaster(Base):
    """Reference table for all known sectors / industries."""
    __tablename__ = "sector_master"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    name           = Column(String(128), unique=True, nullable=False)
    gics_code      = Column(String(16))    # GICS sector code (optional)
    description    = Column(Text)

    securities     = relationship("Security", back_populates="sector")

    def __repr__(self):
        return f"<SectorMaster name='{self.name}'>"


class Client(Base):
    __tablename__ = "clients"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    client_code    = Column(String(32), unique=True, nullable=False)
    rm_id = Column(Integer, ForeignKey("relationship_manager.id"), nullable=False)
    name           = Column(String(256), nullable=False)
    email          = Column(String(256))
    phone          = Column(String(32))
    risk_profile   = Column(String(32))   # Conservative / Moderate / Aggressive
    age = Column(Integer)
    profession = Column(String(100))
    preference = Column(String(100))
    service_model = Column(String(100))
    investment_goals = Column(String(255))

    created_at     = Column(DateTime, default=datetime.utcnow)

    relationship_manager = relationship(
         "RelationshipManager",
          back_populates="clients"
    )

    personal_details = relationship(
          "ClientPersonalDetails",
           back_populates="client",
           uselist=False
    )

    meet = relationship(
           "Meeting",
            back_populates="meeting_client",
            cascade="all, delete-orphan"
    )

    client_summary = relationship(
                    "ClientMeetingSummary",
                     back_populates="client_meeting_data",
                     cascade="all, delete-orphan"
            )

    accounts       = relationship("Account", back_populates="client",
                                  cascade="all, delete-orphan")

    preferences = relationship("ClientPreference", back_populates="client")

    risk_overview = relationship(
        "ClientRiskOverview",
        back_populates="client"
    )

    theme_matches = relationship(
        "ClientThemeMatch",
        back_populates="client",
        cascade="all, delete-orphan"
    )

    recordings = relationship(
        "MeetingRecording"
    )

#     outlook = relationship(
#         "ClientOutlook",
#         back_populates="client",
#         uselist=False,
#         cascade="all, delete-orphan"
#     )
#
#     ai_talking_points = relationship(
#         "ClientAITalkingPoints",
#         back_populates="client",
#         uselist=False,
#         cascade="all, delete-orphan"
#     )
#
#     fund_recommendations = relationship(
#         "ClientFundRecommendation",
#         back_populates="client",
#         uselist=False,
#         cascade="all, delete-orphan"
#     )
#
#     sector_recommendations = relationship(
#         "ClientSectorRecommendation",
#         back_populates="client",
#         cascade="all, delete-orphan"
#     )

    def __repr__(self):
        return f"<Client code={self.client_code} name='{self.name}'>"

# ---------------- RM ----------------

class RelationshipManager(Base):
    __tablename__ = "relationship_manager"

    id = Column(Integer, primary_key=True, autoincrement=True)

    rm_code = Column(String(32), unique=True, nullable=False)
    name = Column(String(256), nullable=False)
    calendar_id = Column(String(255), nullable=True)
    email = Column(String(255), nullable=True)

    clients = relationship(
        "Client",
        back_populates="relationship_manager",
        cascade="all,delete-orphan"
    )

    meetings = relationship(
        "Meeting",
        back_populates="rm",
        cascade="all,delete-orphan"
    )

    rm_meeting_summary = relationship(
        "ClientMeetingSummary",
        back_populates="rm_summary",
        cascade="all,delete-orphan"
    )

# ---------------- Meetings ----------------

class Meeting(Base):
    __tablename__ = "meetings"

    id = Column(Integer, primary_key=True, autoincrement=True)

    rm_id = Column(
        Integer,
        ForeignKey("relationship_manager.id"),
        nullable=False
    )

    client_id = Column(
        String,
        ForeignKey("clients.id"),
        nullable=False
    )

    title = Column(String(255))
    date = Column(Date)
    time = Column(Time)

    location = Column(String(255))
    platform = Column(String(100))

    rm = relationship(
        "RelationshipManager",
        back_populates="meetings"
    )

    meeting_client = relationship(
        "Client",
        back_populates="meet"
    )

    briefs = relationship(
        "Brief",
        back_populates="meeting",
        cascade="all, delete-orphan"
    )

    recordings = relationship(
        "MeetingRecording",
        back_populates="meeting",
        cascade="all, delete-orphan"
    )

    meeting_summaries = relationship(
        "ClientMeetingSummary",
        back_populates="meeting"
    )

# ---------------- Brief ----------------

class Brief(Base):
    __tablename__ = "briefs"

    id = Column(Integer, primary_key=True, autoincrement=True)

    meeting_id = Column(
        Integer,
        ForeignKey("meetings.id"),
        nullable=False,
        index=True
    )

    status = Column(
        String(30),
        nullable=False,
        default="IN_PROGRESS"
    )

    created_at = Column(
        DateTime,
        default=datetime.utcnow,
        nullable=False
    )

    completed_at = Column(DateTime, nullable=True)

    meeting = relationship(
        "Meeting",
        back_populates="briefs"
    )

    outlook = relationship(
        "ClientOutlook",
        back_populates="brief",
        uselist=False,
        cascade="all, delete-orphan"
    )

    ai_talking_points = relationship(
        "ClientAITalkingPoints",
        back_populates="brief",
        uselist=False,
        cascade="all, delete-orphan"
    )

    fund_recommendations = relationship(
        "ClientFundRecommendation",
        back_populates="brief",
        uselist=False,
        cascade="all, delete-orphan"
    )

    sector_recommendations = relationship(
        "ClientSectorRecommendation",
        back_populates="brief",
        cascade="all, delete-orphan"
    )


# ---------------- Personal Details ----------------

class ClientPersonalDetails(Base):
    __tablename__ = "client_personal_details"

    id = Column(Integer, primary_key=True)

    client_id = Column(
        String(32),
        ForeignKey("clients.id"),
        unique=True,
        nullable=False
    )

    marital_status = Column(String(50))
    kids_details = Column(String(255))
    date_of_Birth = Column(String(20))
    hobbies = Column(String(255))
    other = Column(String(500))
    client_constraints = Column(String(500))

    client = relationship(
        "Client",
        back_populates="personal_details"
    )


# ---------------- Meeting Summary ----------------

class ClientMeetingSummary(Base):
    __tablename__ = "client_meeting_summary"

    id = Column(Integer, primary_key=True)

    rm_id = Column(
        Integer,
        ForeignKey("relationship_manager.id"),
        nullable=False
    )

    client_id = Column(
            String,
            ForeignKey("clients.id"),
            nullable=False
        )

    meeting_id = Column(
        Integer,
        ForeignKey("meetings.id"),
        nullable=False
    )

    main_discussion_points = Column(JSON)
    last_meeting_date = Column(Date)
    client_questions = Column(JSON)
    action_items = Column(JSON)
    is_approved = Column(Boolean,nullable=False,default=False)
    approved_datetime = Column(DateTime,nullable=True)

    rm_summary = relationship(
        "RelationshipManager",
        back_populates="rm_meeting_summary"
    )

    client_meeting_data = relationship(
                "Client",
                back_populates="client_summary"
            )

    meeting = relationship(
                "Meeting",
                back_populates="meeting_summaries"
            )


class MeetingRecording(Base):

    __tablename__ = "meeting_recordings"

    id = Column(
        Integer,
        primary_key=True,
        autoincrement=True
    )

    meeting_id = Column(
        Integer,
        ForeignKey("meetings.id"),
        nullable=False
    )

    client_id = Column(
        String,
        ForeignKey("clients.id"),
        nullable=False
    )

    container_name = Column(
        String(255),
        nullable=False
    )

    blob_name = Column(
        String(1000),
        nullable=False
    )

    file_name = Column(
        String(255),
        nullable=False
    )

    status = Column(
        String(50),
        default="UPLOADED"
    )

    uploaded_at = Column(
        DateTime,
        default=datetime.utcnow
    )

    meeting = relationship(
        "Meeting",
        back_populates="recordings"
    )

    client = relationship(
        "Client"
    )

class Account(Base):
    __tablename__ = "accounts"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    account_number = Column(String(64), unique=True, nullable=False)
    client_id      = Column(Integer, ForeignKey("clients.id"), nullable=False)
    account_type   = Column(Enum(AccountTypeEnum), default=AccountTypeEnum.INDIVIDUAL)
    currency       = Column(String(8), default="EUR")
    is_active      = Column(Boolean, default=True)
    opened_at      = Column(DateTime, default=datetime.utcnow)

    client         = relationship("Client",    back_populates="accounts")
    transactions = relationship("Transaction", back_populates="account")
    portfolios     = relationship("Portfolio", back_populates="account",
                                  cascade="all, delete-orphan")


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id"),nullable=False)
    transaction_type = Column(String(10), nullable=False)
    ticker = Column(String(16), ForeignKey("securities.ticker"), nullable=False)
    product_name = Column(String(100), nullable=False)
    amount = Column(Float, nullable=False)
    currency = Column( String(10),nullable=False)
    transaction_date = Column(Date, nullable=False)

    account = relationship(
        "Account",
        back_populates="transactions"
    )


class Portfolio(Base):
    __tablename__ = "portfolios"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    portfolio_code = Column(String(64), unique=True, nullable=False)
    account_id     = Column(Integer, ForeignKey("accounts.id"), nullable=False)
    name           = Column(String(256))
    strategy       = Column(String(128))     # Growth / Income / Balanced etc.
    inception_date = Column(DateTime)
    total_value    = Column(Float, default=0.0)
    last_valued_at = Column(DateTime)

    account        = relationship("Account",  back_populates="portfolios")
    holdings       = relationship("Holding",  back_populates="portfolio",
                                  cascade="all, delete-orphan")


class Security(Base):
    __tablename__ = "securities"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    ticker         = Column(String(16), unique=True, nullable=False)
    name           = Column(String(256))
    isin           = Column(String(12))
    security_type  = Column(String(32))   # EQUITY / ETF / BOND / CRYPTO
    exchange       = Column(String(32))   # NYSE / NASDAQ / LSE
    sector_id      = Column(Integer, ForeignKey("sector_master.id"))
    currency       = Column(String(8), default="EUR")
    last_price     = Column(Float)
    last_price_at  = Column(DateTime)

    sector         = relationship("SectorMaster", back_populates="securities")
    holdings       = relationship("Holding",      back_populates="security")
    price_history  = relationship("SecurityPriceHistory",  back_populates="security")

class SecurityPriceHistory(Base):
    __tablename__ = "security_price_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ticker = Column(String(16), ForeignKey("securities.ticker"), nullable=False)
    month = Column(String(10), nullable=False)
    year = Column(Integer, nullable=False)
    price = Column(Float, nullable=True)
    security = relationship(  "Security", back_populates="price_history")


class Holding(Base):
    __tablename__ = "holdings"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    portfolio_id   = Column(Integer, ForeignKey("portfolios.id"), nullable=False)
    security_id    = Column(Integer, ForeignKey("securities.id"), nullable=False)
    quantity       = Column(Float, nullable=False)
    avg_cost       = Column(Float)
    current_value  = Column(Float)
    weight_pct     = Column(Float)             # % of portfolio
    as_of_date     = Column(DateTime, default=datetime.utcnow)

    portfolio      = relationship("Portfolio", back_populates="holdings")
    security       = relationship("Security",  back_populates="holdings")

    __table_args__ = (
        UniqueConstraint("portfolio_id", "security_id", name="uq_portfolio_security"),
    )

class ClientPreference(Base):
    __tablename__ = "client_preferences"

    id = Column(Integer, primary_key=True, autoincrement=True)
    client_id = Column(String, ForeignKey("clients.id"), nullable=False)
    security_type = Column(String(32), nullable=False)
    bandwidth_min = Column(Float)
    bandwidth_max = Column(Float)

    client = relationship("Client", back_populates="preferences")

class ClientRiskOverview(Base):
    __tablename__ = "client_risk_overview"

    id = Column(Integer, primary_key=True, autoincrement=True)
    client_id = Column(
        String,
        ForeignKey("clients.id"),
        nullable=False
    )
    concentration_pct = Column(String(10))
    concentration_asset = Column(String(30))
    sharpe_ratio = Column(String(10))
    value_at_risk = Column(String(20))
    max_drawdown = Column(String(10))

    client = relationship("Client", back_populates="risk_overview")



class ClientThemeMatch(Base):
    """
    Step 3 output: which themes are relevant to which client's holdings,
    and how much portfolio exposure backs that relevance.
    """
    __tablename__ = "client_theme_matches"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    client_id     = Column(Integer, ForeignKey("clients.id"), nullable=False)
    theme_id      = Column(Integer, ForeignKey("themes.id"), nullable=False)
    matched_at    = Column(DateTime, default=datetime.utcnow)

    # Which sectors in the portfolio triggered this match
    matched_sectors = Column(Text)          # JSON list e.g. ["Semiconductors","Technology"]
    # Total portfolio value exposed to this theme
    exposure_value  = Column(Float, default=0.0)
    # % of portfolio exposed
    exposure_pct    = Column(Float, default=0.0)
    # Highest sentiment from SectorTags for this theme
    sentiment       = Column(Enum(SentimentEnum))
    # Highest confidence score across matched tags
    confidence      = Column(Float, default=0.0)

    client = relationship("Client", back_populates="theme_matches")
    theme  = relationship("Theme", back_populates="client_matches")

    __table_args__ = (
        UniqueConstraint("client_id", "theme_id", name="uq_client_theme"),
    )

class ClientOutlook(Base):
    """
    Step 5 output: AI- generated market outlook for a client,
    contextual to
    their portfolio, matched themes, and recent news drivers.
    """
    __tablename__ = "client_outlooks"

    id                  = Column(Integer, primary_key=True, autoincrement=True)
#     client_id           = Column(Integer, ForeignKey("clients.id"), nullable=False, unique=True)
    brief_id           = Column(Integer, ForeignKey("briefs.id"), nullable=False, unique=True)
    generated_at        = Column(DateTime, default=datetime.utcnow)
    headline_outlook    = Column(Text, nullable=False) # The narrative paragraph
    drivers             = Column(Text) # JSON list of {title, commentary}
    citation            = Column(Text)

#     client = relationship("Client", back_populates = "outlook")
    brief = relationship(
        "Brief",
        back_populates="outlook"
    )

class ClientAITalkingPoints(Base):
    __tablename__ = "client_ai_talking_points"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brief_id = Column(Integer,ForeignKey("briefs.id"), nullable=False,unique=True)
    conversation_openers = Column(JSON)
    conversation_openers_citation = Column(JSON)
    portfolio_discussion = Column(JSON)
    portfolio_discussion_citation = Column(JSON)
    product_introduction = Column(JSON)
    product_introduction_citation = Column(JSON)
    anticipated_objections = Column(JSON)
    anticipated_objections_citation = Column(JSON)

    brief = relationship(
        "Brief",
        back_populates="ai_talking_points"
    )

#     client = relationship("Client",back_populates="ai_talking_points")


# ═══════════════════════════════════════════════
#  STEP 8B — SECTOR RECOMMENDATIONS
# ═══════════════════════════════════════════════

class ClientSectorRecommendation(Base):
    """
    Step 8 Part 1 output:
    Sector-level BUY / HOLD / SELL recommendations generated
    using market outlook, themes and sector sentiment.

    One row per client per sector.
    """

    __tablename__ = "client_sector_recommendations"

    id = Column(Integer,primary_key=True,autoincrement=True)
    brief_id = Column( Integer,ForeignKey("briefs.id"), nullable=False)
    sector_name = Column(String(128),nullable=False )
    action = Column(  String(20),nullable=False )       # BUY / HOLD / SELL

    signal_score = Column(  Float, nullable=False)

    description = Column(Text)       # AI-generated one-line explanation

    generated_at = Column(
        DateTime,
        default=datetime.utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "brief_id",
            "sector_name",
            name="uq_client_sector_recommendation"
        ),
    )

    brief = relationship(
        "Brief",
        back_populates="sector_recommendations"
    )

    def __repr__(self):
        return (
            f"<ClientSectorRecommendation "
            f"brief_id={self.brief_id}"
            f"sector='{self.sector_name}' "
            f"action='{self.action}'>"
        )

# ═══════════════════════════════════════════════
#  STEP 8 — FUND RECOMMENDATIONS
# ═══════════════════════════════════════════════

class ClientFundRecommendation(Base):
    """
    Step 8 output: AI-scored and ranked fund recommendations per client.

    recommendations — JSON list of:
      {
        rank, fund_id, fund_name,
        action: BUY | HOLD | SWITCH | SELL,
        priority: High | Medium | Low,
        total_score,
        score_breakdown: {theme_alignment, diversification,
                          performance, cost_efficiency, risk_match},
        rationale,
        suggested_allocation_pct
      }
    """
    __tablename__ = "client_fund_recommendations"

    id                  = Column(Integer, primary_key=True, autoincrement=True)
    brief_id           = Column(Integer, ForeignKey("briefs.id"),
                                 nullable=False, unique=True)
    generated_at        = Column(DateTime, default=datetime.utcnow)
    mifid_suitability   = Column(String(256))   # e.g. "All Pass – Suitability validated against Aggressive (RP5)"
    portfolio_rationale = Column(Text)
    recommendations     = Column(Text)          # JSON list
    citation            = Column(Text)

#     client = relationship("Client", back_populates="fund_recommendations")
    brief = relationship(
        "Brief",
        back_populates="fund_recommendations"
    )

    def __repr__(self):
        return f"<ClientFundRecommendation  brief_id={self.brief_id}>"

# ═══════════════════════════════════════════════
#  FUND MASTER / FUND LIST
# ═══════════════════════════════════════════════

class FundList(Base):
    """
    Master list of funds available for Step 8 investment recommendations.

    Funds are mapped to sectors and contain the suitability attributes
    currently used by the recommendation logic.

    Step 8 retrieves funds from this table instead of using the
    hardcoded FUND_UNIVERSE dictionary.
    """

    __tablename__ = "fund_list"

    id = Column(Integer,primary_key=True, autoincrement=True)

    fund_id = Column(
        String(50),
        unique=True,
        nullable=False
    )

    fund_name = Column(
        String(256),
        nullable=False
    )

    sector = Column(
        String(128),
        nullable=False
    )

    risk = Column(
        String(50),
        nullable=False
    )

    investment_style = Column(
        String(50),
        nullable=False
    )

    def __repr__(self):
        return (
            f"<FundList "
            f"fund_id='{self.fund_id}' "
            f"fund_name='{self.fund_name}' "
            f"sector='{self.sector}' "
            f"risk='{self.risk}'>"
        )



# ═══════════════════════════════════════════════
#  DB FACTORY
# ═══════════════════════════════════════════════

def get_engine(database_url: str):
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    return create_engine(database_url, connect_args=connect_args, echo=False)

def get_session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)

def init_db(database_url: str):
    """Create all tables if they don't exist."""
    engine = get_engine(database_url)
    Base.metadata.create_all(engine)
    return engine