# sdg_config.py — SDG Syllabus Analyzer: Configuration
# EU Green Alliance · OVGU · UNESCO UNEVOC Center Magdeburg
#
# Edit this file to adjust model, paths, and measurement settings.
# All other scripts import from here — single source of truth.

from pathlib import Path

# ── Ollama settings ────────────────────────────────────────────────────────
# Run `ollama list` in terminal to see available model names
OLLAMA_BASE_URL = "http://localhost:11434"
MODEL_NAME      = "gemma3:12b"
OLLAMA_TEMPERATURE = 0.0            # 0 = deterministic, crucial for reproducibility
OLLAMA_TIMEOUT     = 120

# ── Measurement settings ───────────────────────────────────────────────────
# Choose the unit of analysis for SDG content counting.
# Recommendation: "paragraph" — best balance of reliability and granularity.
#   "sentence"  → fine-grained, risk of over-counting adjacent sentences
#   "paragraph" → natural educational unit, recommended for pilot
#   "section"   → coarse (whole modules), fewer LLM calls, less evidence
MEASUREMENT_UNIT = "paragraph"

# Minimum character length to include (filters out headers, whitespace lines)
MIN_UNIT_LENGTH = 50

# Confidence threshold: units classified below this are counted as uncertain
# and excluded from the SDG score (they are still logged to CSV for review)
CONFIDENCE_THRESHOLD = 0.55

# Keyword pre-filter: skip obvious non-SDG units before sending to LLM.
# Reduces LLM calls by ~60–70% and speeds up large batches significantly.
USE_KEYWORD_PREFILTER  = True
PREFILTER_CONFIDENCE   = 0.85   # assigned to keyword-matched units

# ── File paths ────────────────────────────────────────────────────────────
DATA_DIR   = Path("./data")
PRE_DIR    = DATA_DIR / "pre"    # pre-intervention syllabi  (.pdf / .docx)
POST_DIR   = DATA_DIR / "post"   # post-intervention syllabi (same filenames)
OUTPUT_DIR = Path("./sdg_output")

# ── SDG keyword dictionary ─────────────────────────────────────────────────
# Extend with discipline-specific or partner-language terms.
# Goal 0 = generic SDG terms (matched but not counted toward a specific goal).
SDG_KEYWORDS: dict[int, list[str]] = {
    0: [
        "sdg", "sustainable development goal", "agenda 2030", "2030 agenda",
        "sustainability", "sustainable development", "united nations goals",
        "global goals"
    ],
    1: [
        "poverty", "income inequality", "social protection", "basic needs",
        "economic vulnerability", "extreme poverty", "poverty reduction"
    ],
    2: [
        "hunger", "food security", "food insecurity", "nutrition",
        "malnutrition", "sustainable agriculture", "food systems",
        "food production", "zero hunger"
    ],
    3: [
        "health", "well-being", "wellbeing", "healthcare", "disease",
        "mortality", "mental health", "public health", "epidemiology",
        "pandemic", "universal health coverage", "health equity"
    ],
    4: [
        "education", "learning", "literacy", "teaching", "curriculum",
        "lifelong learning", "vocational training", "tvet",
        "higher education", "inclusive education", "educational quality",
        "skill development", "learning outcome", "competency"
    ],
    5: [
        "gender equality", "gender equity", "women empowerment",
        "gender discrimination", "gender gap", "feminist", "patriarchy",
        "women in stem", "gender-based violence", "gender parity"
    ],
    6: [
        "clean water", "sanitation", "water management", "wastewater",
        "water scarcity", "water quality", "drinking water", "hygiene",
        "water access"
    ],
    7: [
        "renewable energy", "clean energy", "energy efficiency",
        "solar energy", "wind energy", "energy access", "energy transition",
        "fossil fuels", "energy poverty", "decarbonization", "energy storage"
    ],
    8: [
        "decent work", "employment", "labor rights", "economic growth",
        "fair wages", "job creation", "working conditions", "unemployment",
        "gig economy", "labor market", "fair work"
    ],
    9: [
        "innovation", "infrastructure", "industry", "industrialization",
        "technology transfer", "research and development", "digitalization",
        "manufacturing", "sustainable industry", "digital transformation"
    ],
    10: [
        "inequality", "social inclusion", "discrimination", "equity",
        "social mobility", "income distribution", "marginalization",
        "equal opportunity", "social justice", "exclusion"
    ],
    11: [
        "sustainable cities", "urban planning", "housing", "urban transport",
        "smart city", "urban resilience", "slum", "urbanization",
        "public space", "urban sustainability", "smart infrastructure"
    ],
    12: [
        "sustainable consumption", "sustainable production", "waste reduction",
        "circular economy", "recycling", "overconsumption",
        "resource efficiency", "supply chain", "responsible production",
        "product lifecycle"
    ],
    13: [
        "climate change", "carbon emissions", "greenhouse gas",
        "global warming", "climate action", "climate adaptation",
        "climate mitigation", "carbon footprint", "net zero",
        "paris agreement", "ipcc", "decarbonization", "carbon neutral"
    ],
    14: [
        "ocean", "marine", "sea level", "fisheries", "aquatic ecosystem",
        "ocean acidification", "marine pollution", "coastal management",
        "blue economy"
    ],
    15: [
        "biodiversity", "ecosystem", "deforestation", "land degradation",
        "wildlife", "forest management", "species extinction", "habitat loss",
        "ecological restoration", "protected areas"
    ],
    16: [
        "peace", "justice", "governance", "rule of law", "corruption",
        "human rights", "democratic institution", "transparency",
        "accountability", "access to justice", "conflict resolution"
    ],
    17: [
        "global partnership", "international cooperation",
        "development finance", "technology transfer", "capacity building",
        "multilateralism", "official development assistance",
        "south-south cooperation", "knowledge sharing"
    ],
}

# Flat list of all keywords for fast scanning
ALL_SDG_KEYWORDS: list[str] = sorted(
    set(kw for kws in SDG_KEYWORDS.values() for kw in kws)
)
