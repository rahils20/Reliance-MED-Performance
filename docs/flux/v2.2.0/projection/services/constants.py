"""Flux-specific choices for the RO Projection app.

All chemistry data (ion properties, default water, K-factors, product recipes and limits) lives in
`projection.services.engine` (Chembond engine v2.0.0) and is re-exported here only where Flux models,
forms or the seed command need it, so there is a single source of truth.
"""
from projection.services import engine

DEFAULT_IONS = engine.DEFAULT_IONS
ION_KEYS = list(engine.ION_PROPS.keys())
ION_LABELS = engine.ION_LABELS

# Fixed "Kem Watreat" catalog (ingredient -> active fraction). Seeded into ProductFormulation /
# FormulationIngredient by `manage.py seed_product_catalog`. Never sent to the browser.
PRODUCT_CATALOG = engine.FORMULATIONS

# Active-ingredient identifiers used across both the fixed product catalog and custom blends.
INGREDIENT_HOMOPOLYMER = 'homopolymer'
INGREDIENT_TERPOLYMER = 'terpolymer'
INGREDIENT_COPOLYMER = 'copolymer'
INGREDIENT_HEDP = 'hedp'
INGREDIENT_ATMP = 'atmp'
INGREDIENT_PBTC = 'pbtc'
INGREDIENT_DETMPA = 'detmpa'
INGREDIENT_PMA = 'pma'
INGREDIENT_SMBS = 'smbs'

INGREDIENT_CHOICES = (
    (INGREDIENT_HOMOPOLYMER, 'Homopolymer'),
    (INGREDIENT_TERPOLYMER, 'Terpolymer'),
    (INGREDIENT_COPOLYMER, 'Copolymer'),
    (INGREDIENT_HEDP, 'HEDP'),
    (INGREDIENT_ATMP, 'ATMP'),
    (INGREDIENT_PBTC, 'PBTC'),
    (INGREDIENT_DETMPA, 'DETMPA'),
    (INGREDIENT_PMA, 'PMA'),
    (INGREDIENT_SMBS, 'SMBS'),
)

MEMBRANE_BWRO = 'bwro'
MEMBRANE_FRRO = 'frro'
MEMBRANE_SWRO = 'swro'

MEMBRANE_TYPE_CHOICES = (
    (MEMBRANE_BWRO, 'Standard Brackish Water (BWRO)'),
    (MEMBRANE_FRRO, 'Fouling Resistant (FRRO)'),
    (MEMBRANE_SWRO, 'Seawater (SWRO)'),
)

MEMBRANE_RECOVERY_DEFAULTS = {
    MEMBRANE_BWRO: (75, '75% - 85%'),
    MEMBRANE_FRRO: (75, '70% - 80%'),
    MEMBRANE_SWRO: (40, '35% - 45%'),
}

# Salt rejection preset when the membrane type changes (as in the engine's Streamlit UI)  [M7]
MEMBRANE_REJECTION_DEFAULTS = {
    MEMBRANE_BWRO: 99.0,
    MEMBRANE_FRRO: 99.0,
    MEMBRANE_SWRO: 99.7,
}

# Acid choices map 1:1 onto engine.ACIDS keys  [M15]
ACID_H2SO4 = 'H2SO4 (98%)'
ACID_HCL = 'HCl (33%)'
ACID_CHOICES = tuple((key, key) for key in engine.ACIDS)

# Input ranges enforced by the form and the engine  [W3]
MIN_TEMP_C, MAX_TEMP_C = 5.0, 45.0
MIN_PH, MAX_PH = 3.0, 11.0
MIN_RECOVERY_PCT, MAX_RECOVERY_PCT = 10.0, 95.0
MIN_REJECTION_PCT, MAX_REJECTION_PCT = 90.0, 99.9
