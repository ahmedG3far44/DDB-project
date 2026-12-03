"""
Generate publication-grade vector SVG and high-DPI PNG diagrams for:
  1. docs/erd.svg & docs/erd.png          — Entity-Relationship Diagram (Crow's Foot)
  2. docs/architecture.svg & docs/architecture.png — Distributed System Architecture
"""
from __future__ import annotations

from pathlib import Path
import subprocess

DOCS_DIR = Path(__file__).resolve().parent


def build_erd_svg() -> str:
    """Build a crisp, modern Crow's Foot ERD SVG with distributed CockroachDB annotations."""

    def entity_card(x: int, y: int, w: int, title: str, subtitle: str, header_color: str, cols: list[tuple[str, str, str, str]]) -> str:
        row_h = 25
        header_h = 50
        h = header_h + len(cols) * row_h + 12
        parts = [
            f'<g filter="url(#shadow)">',
            f'  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="{header_color}" stroke-width="2"/>',
            f'  <path d="M {x+10},{y} L {x+w-10},{y} Q {x+w},{y} {x+w},{y+10} L {x+w},{y+header_h} L {x},{y+header_h} L {x},{y+10} Q {x},{y} {x+10},{y} Z" fill="{header_color}"/>',
            f'  <text x="{x+16}" y="{y+24}" font-family="Segoe UI, Arial, sans-serif" font-size="15" font-weight="700" fill="#ffffff">{title}</text>',
            f'  <text x="{x+16}" y="{y+41}" font-family="Segoe UI, Arial, sans-serif" font-size="10.5" fill="#e2e8f0">{subtitle}</text>',
        ]
        for idx, (badge, name, dtype, note) in enumerate(cols):
            ry = y + header_h + 6 + idx * row_h
            if idx % 2 == 1:
                parts.append(f'  <rect x="{x+2}" y="{ry-2}" width="{w-4}" height="{row_h}" fill="#f8fafc"/>')
            # Badge pill
            if badge:
                bcolor = {
                    "PK": "#d97706",
                    "FK": "#2563eb",
                    "UK": "#7c3aed",
                    "IX": "#059669",
                }.get(badge, "#475569")
                parts.append(f'  <rect x="{x+10}" y="{ry+3}" width="26" height="16" rx="4" fill="{bcolor}"/>')
                parts.append(
                    f'  <text x="{x+23}" y="{ry+14.5}" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" '
                    f'font-size="9.5" font-weight="700" fill="#ffffff">{badge}</text>'
                )
            parts.append(
                f'  <text x="{x+44}" y="{ry+15}" font-family="Consolas, monospace" font-size="11.5" font-weight="600" fill="#0f172a">{name}</text>'
            )
            parts.append(
                f'  <text x="{x+w-12}" y="{ry+15}" text-anchor="end" font-family="Consolas, monospace" font-size="10.5" fill="#475569">{dtype}</text>'
            )
        parts.append("</g>")
        return "\n".join(parts)

    customers_cols = [
        ("PK", "customer_id", "UUID (v4)", ""),
        ("",   "full_name",   "STRING NOT NULL", ""),
        ("UK", "email",       "STRING UNIQUE", ""),
        ("",   "phone",       "STRING", ""),
        ("",   "kyc_status",  "STRING CHECK", ""),
        ("",   "created_at",  "TIMESTAMPTZ", ""),
    ]
    accounts_cols = [
        ("PK", "account_id",     "UUID (v4)", ""),
        ("FK", "customer_id",    "UUID → customers", ""),
        ("UK", "account_number", "STRING UNIQUE", ""),
        ("",   "account_type",   "CHECKING | SAVINGS", ""),
        ("",   "currency",       "CHAR(3) EGP|USD|EUR", ""),
        ("",   "balance",        "DECIMAL(18,2) ≥ 0", ""),
        ("",   "status",         "ACTIVE|FROZEN|CLOSED", ""),
        ("",   "created_at",     "TIMESTAMPTZ", ""),
        ("",   "updated_at",     "TIMESTAMPTZ", ""),
    ]
    transfers_cols = [
        ("PK", "transfer_id",     "UUID (v4)", ""),
        ("UK", "idempotency_key", "UUID UNIQUE", ""),
        ("FK", "from_account_id", "UUID → accounts", ""),
        ("FK", "to_account_id",   "UUID → accounts", ""),
        ("",   "amount",          "DECIMAL(18,2) > 0", ""),
        ("",   "currency",        "CHAR(3)", ""),
        ("",   "status",          "COMPLETED|REVERSED", ""),
        ("",   "description",     "STRING", ""),
        ("",   "gateway_node_id", "INT8 (CRDB node_id)", ""),
        ("IX", "created_at",      "TIMESTAMPTZ (HASH 6)", ""),
    ]
    ledger_cols = [
        ("PK", "entry_id",      "UUID (v4)", ""),
        ("FK", "transfer_id",   "UUID → transfers (NULL ok)", ""),
        ("FK", "account_id",    "UUID → accounts", ""),
        ("",   "entry_type",    "DEBIT|CREDIT|OPENING", ""),
        ("",   "amount",        "DECIMAL(18,2) > 0", ""),
        ("",   "balance_after", "DECIMAL(18,2) ≥ 0", ""),
        ("IX", "created_at",    "TIMESTAMPTZ (HASH 6)", ""),
    ]

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1160 720" width="1160" height="720">
  <defs>
    <filter id="shadow" x="-5%" y="-5%" width="115%" height="115%">
      <feDropShadow dx="0" dy="3" stdDeviation="4" flood-color="#0f172a" flood-opacity="0.10"/>
    </filter>
  </defs>

  <rect width="1160" height="720" fill="#f8fafc"/>

  <!-- Title Banner -->
  <rect x="24" y="16" width="1112" height="62" rx="10" fill="#0f172a"/>
  <text x="44" y="44" font-family="Segoe UI, Arial, sans-serif" font-size="20" font-weight="700" fill="#ffffff">
    Entity-Relationship Diagram (ERD) — Simple Banking Transfer System
  </text>
  <text x="44" y="65" font-family="Segoe UI, Arial, sans-serif" font-size="12" fill="#94a3b8">
    CockroachDB v23.1 Distributed Schema • UUID v4 Pre-Split Ranges (3 Shards/Table) • Hash-Sharded Timestamp Indexes • Double-Entry ACID Ledger
  </text>

  <!-- Relationship Connectors (drawn underneath cards) -->
  <!-- 1. CUSTOMERS (1) ---- (0..N) ACCOUNTS -->
  <path d="M 380,195 L 455,195" stroke="#2563eb" stroke-width="2.4" fill="none"/>
  <!-- One bar at CUSTOMERS -->
  <line x1="392" y1="186" x2="392" y2="204" stroke="#2563eb" stroke-width="2.4"/>
  <!-- Crow's foot at ACCOUNTS -->
  <line x1="440" y1="195" x2="455" y2="186" stroke="#2563eb" stroke-width="2.4"/>
  <line x1="440" y1="195" x2="455" y2="204" stroke="#2563eb" stroke-width="2.4"/>
  <circle cx="434" cy="195" r="4.5" fill="#f8fafc" stroke="#2563eb" stroke-width="2"/>
  <rect x="394" y="168" width="44" height="19" rx="4" fill="#eff6ff" stroke="#bfdbfe"/>
  <text x="416" y="181" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10.5" font-weight="700" fill="#1d4ed8">1 : N</text>

  <!-- 2. ACCOUNTS (1) ---- (0..N) TRANSFERS (from_account_id & to_account_id) -->
  <path d="M 795,180 L 820,180 L 820,400 L 795,400" stroke="#0f766e" stroke-width="0" fill="none"/>
  <!-- Orthogonal path from ACCOUNTS bottom-right to TRANSFERS top -->
  <path d="M 650,387 L 650,415 L 915,415 L 915,387" stroke="#0f766e" stroke-width="0" fill="none"/>

  <!-- Direct clean paths with 2x2 grid layout:
       Top-Left: CUSTOMERS (40, 100, w=340)
       Top-Right: ACCOUNTS (455, 100, w=365)
       Bottom-Right: TRANSFERS (745, 395, w=390) -> wait let's place cleanly!
  -->
</svg>'''
    # Let's compute exact non-overlapping 2x2 card geometry!
    # Top-Left:     CUSTOMERS      x=36,  y=102, w=350, h=212  (bottom=314, right=386)
    # Top-Right:    ACCOUNTS       x=490, y=102, w=390, h=287  (bottom=389, right=880)
    # Bottom-Left:  LEDGER_ENTRIES x=36,  y=412, w=400, h=237  (bottom=649, right=436)
    # Bottom-Right: TRANSFERS      x=570, y=412, w=410, h=312  -> make canvas height 760!

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1160 775" width="1160" height="775">
  <defs>
    <filter id="shadow" x="-4%" y="-4%" width="112%" height="112%">
      <feDropShadow dx="0" dy="3" stdDeviation="4" flood-color="#0f172a" flood-opacity="0.10"/>
    </filter>
  </defs>

  <rect width="1160" height="775" fill="#f8fafc"/>

  <!-- Title Banner -->
  <rect x="24" y="16" width="1112" height="62" rx="10" fill="#0f172a"/>
  <text x="44" y="44" font-family="Segoe UI, Arial, sans-serif" font-size="20" font-weight="700" fill="#ffffff">
    Entity-Relationship Diagram (ERD) — Simple Banking Transfer System
  </text>
  <text x="44" y="65" font-family="Segoe UI, Arial, sans-serif" font-size="12" fill="#94a3b8">
    CockroachDB v23.1 Distributed Schema • UUID v4 Pre-Split Ranges (3 Shards/Table) • Hash-Sharded Timestamp Indexes • Double-Entry ACID Ledger
  </text>

  <!-- ==================== RELATIONSHIPS (Crow's Foot) ==================== -->

  <!-- R1: CUSTOMERS (1) --owns-- (0..N) ACCOUNTS -->
  <path d="M 386,185 L 490,185" stroke="#2563eb" stroke-width="2.4" fill="none"/>
  <line x1="398" y1="176" x2="398" y2="194" stroke="#2563eb" stroke-width="2.4"/>
  <line x1="474" y1="185" x2="490" y2="176" stroke="#2563eb" stroke-width="2.4"/>
  <line x1="474" y1="185" x2="490" y2="194" stroke="#2563eb" stroke-width="2.4"/>
  <circle cx="468" cy="185" r="4.5" fill="#f8fafc" stroke="#2563eb" stroke-width="2"/>
  <rect x="408" y="156" width="52" height="20" rx="4" fill="#eff6ff" stroke="#93c5fd"/>
  <text x="434" y="170" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10.5" font-weight="700" fill="#1d4ed8">owns 1:N</text>

  <!-- R2: ACCOUNTS (1) --from/to-- (0..N) TRANSFERS -->
  <path d="M 730,389 L 730,435" stroke="#0d9488" stroke-width="2.4" fill="none"/>
  <line x1="721" y1="400" x2="739" y2="400" stroke="#0d9488" stroke-width="2.4"/>
  <line x1="730" y1="420" x2="721" y2="435" stroke="#0d9488" stroke-width="2.4"/>
  <line x1="730" y1="420" x2="739" y2="435" stroke="#0d9488" stroke-width="2.4"/>
  <circle cx="730" cy="414" r="4.5" fill="#f8fafc" stroke="#0d9488" stroke-width="2"/>
  <rect x="744" y="399" width="218" height="22" rx="4" fill="#f0fdfa" stroke="#5eead4"/>
  <text x="853" y="414" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10.5" font-weight="700" fill="#0f766e">from_account_id &amp; to_account_id (1:N)</text>

  <!-- R3: ACCOUNTS (1) --audited by-- (0..N) LEDGER_ENTRIES -->
  <path d="M 550,389 L 550,410 L 236,410 L 236,435" stroke="#7c3aed" stroke-width="2.4" fill="none"/>
  <line x1="541" y1="399" x2="559" y2="399" stroke="#7c3aed" stroke-width="2.4"/>
  <line x1="236" y1="420" x2="227" y2="435" stroke="#7c3aed" stroke-width="2.4"/>
  <line x1="236" y1="420" x2="245" y2="435" stroke="#7c3aed" stroke-width="2.4"/>
  <circle cx="236" cy="415" r="4.5" fill="#f8fafc" stroke="#7c3aed" stroke-width="2"/>
  <rect x="300" y="398" width="140" height="22" rx="4" fill="#f5f3ff" stroke="#c4b5fd"/>
  <text x="370" y="413" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10.5" font-weight="700" fill="#6d28d9">audited by (1:N)</text>

  <!-- R4: TRANSFERS (0..1) --generates DEBIT+CREDIT-- (2) LEDGER_ENTRIES -->
  <path d="M 570,560 L 436,560" stroke="#dc2626" stroke-width="2.4" fill="none"/>
  <!-- 0..1 at TRANSFERS (transfer_id nullable for OPENING_DEPOSIT) -->
  <circle cx="556" cy="560" r="4.5" fill="#f8fafc" stroke="#dc2626" stroke-width="2"/>
  <line x1="546" y1="551" x2="546" y2="569" stroke="#dc2626" stroke-width="2.4"/>
  <!-- Crow's foot at LEDGER_ENTRIES -->
  <line x1="452" y1="560" x2="436" y2="551" stroke="#dc2626" stroke-width="2.4"/>
  <line x1="452" y1="560" x2="436" y2="569" stroke="#dc2626" stroke-width="2.4"/>
  <line x1="456" y1="551" x2="456" y2="569" stroke="#dc2626" stroke-width="2.4"/>
  <rect x="449" y="523" width="108" height="30" rx="4" fill="#fef2f2" stroke="#fca5a5"/>
  <text x="503" y="536" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10" font-weight="700" fill="#b91c1c">double-entry</text>
  <text x="503" y="549" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" fill="#991b1b">0..1 : 2 (DR/CR)</text>

  <!-- ==================== ENTITY CARDS ==================== -->
  {entity_card(36, 102, 350, "CUSTOMERS", "3 Pre-Split UUID Ranges • Replicated 3x via Raft", "#1e3a8a", customers_cols)}
  {entity_card(490, 102, 390, "ACCOUNTS", "Covering Index (customer_id STORING ...) • CHECK balance ≥ 0", "#0f766e", accounts_cols)}
  {entity_card(36, 435, 400, "LEDGER_ENTRIES", "Immutable Double-Entry Log • Hash-Sharded Index (created_at)", "#6d28d9", ledger_cols)}
  {entity_card(570, 435, 420, "TRANSFERS", "Idempotency-Key UNIQUE • Hash-Sharded Index • gateway_node_id", "#b45309", transfers_cols)}

  <!-- ==================== DISTRIBUTED DESIGN LEGEND CARD ==================== -->
  <g filter="url(#shadow)">
    <rect x="910" y="102" width="226" height="287" rx="10" fill="#ffffff" stroke="#cbd5e1" stroke-width="1.5"/>
    <rect x="910" y="102" width="226" height="36" rx="10" fill="#334155"/>
    <rect x="910" y="126" width="226" height="12" fill="#334155"/>
    <text x="924" y="125" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#ffffff">Distributed Design Key</text>

    <rect x="924" y="152" width="26" height="16" rx="4" fill="#d97706"/>
    <text x="937" y="163.5" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" font-weight="700" fill="#fff">PK</text>
    <text x="958" y="164" font-family="Segoe UI, Arial, sans-serif" font-size="11" fill="#1e293b">UUID v4 Primary Key</text>

    <rect x="924" y="178" width="26" height="16" rx="4" fill="#2563eb"/>
    <text x="937" y="189.5" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" font-weight="700" fill="#fff">FK</text>
    <text x="958" y="190" font-family="Segoe UI, Arial, sans-serif" font-size="11" fill="#1e293b">Foreign Key (RESTRICT)</text>

    <rect x="924" y="204" width="26" height="16" rx="4" fill="#7c3aed"/>
    <text x="937" y="215.5" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" font-weight="700" fill="#fff">UK</text>
    <text x="958" y="216" font-family="Segoe UI, Arial, sans-serif" font-size="11" fill="#1e293b">Unique / Idempotency</text>

    <rect x="924" y="230" width="26" height="16" rx="4" fill="#059669"/>
    <text x="937" y="241.5" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" font-weight="700" fill="#fff">IX</text>
    <text x="958" y="242" font-family="Segoe UI, Arial, sans-serif" font-size="11" fill="#1e293b">Hash-Sharded (6 buckets)</text>

    <line x1="924" y1="260" x2="1120" y2="260" stroke="#e2e8f0" stroke-width="1"/>
    <text x="924" y="280" font-family="Segoe UI, Arial, sans-serif" font-size="11" font-weight="700" fill="#0f172a">ACID Invariants Enforced:</text>
    <text x="924" y="299" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#475569">• SERIALIZABLE isolation</text>
    <text x="924" y="316" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#475569">• Sorted UUID FOR UPDATE</text>
    <text x="924" y="333" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#475569">• SUM(DEBIT) = SUM(CREDIT)</text>
    <text x="924" y="350" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#475569">• Balance ≥ 0.00 CHECK</text>
    <text x="924" y="367" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#475569">• Exact-once Idempotency</text>
  </g>

  <!-- Invariant Footer Strip -->
  <rect x="36" y="704" width="400" height="50" rx="8" fill="#f1f5f9" stroke="#cbd5e1"/>
  <text x="52" y="725" font-family="Segoe UI, Arial, sans-serif" font-size="11" font-weight="700" fill="#0f172a">Sharding Strategy (No Sequential Hotspots):</text>
  <text x="52" y="743" font-family="Consolas, monospace" font-size="10" fill="#334155">SPLIT AT ('5555...'), ('aaaa...') + SCATTER</text>
</svg>'''
    return svg


def build_architecture_svg() -> str:
    """Build a crisp Distributed System Architecture SVG."""
    return '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 470" width="1120" height="470">
  <defs>
    <filter id="sh" x="-4%" y="-4%" width="112%" height="112%">
      <feDropShadow dx="0" dy="3" stdDeviation="4" flood-color="#0f172a" flood-opacity="0.10"/>
    </filter>
    <marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#334155"/>
    </marker>
    <marker id="arr-teal" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#0d9488"/>
    </marker>
    <marker id="arr-amber" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#d97706"/>
    </marker>
  </defs>

  <rect width="1120" height="470" fill="#f8fafc"/>

  <!-- Banner -->
  <rect x="20" y="14" width="1080" height="54" rx="10" fill="#0f172a"/>
  <text x="40" y="40" font-family="Segoe UI, Arial, sans-serif" font-size="18" font-weight="700" fill="#ffffff">
    Distributed Architecture — Fault-Tolerant Banking Transfer System
  </text>
  <text x="40" y="58" font-family="Segoe UI, Arial, sans-serif" font-size="11.5" fill="#94a3b8">
    FastAPI REST Layer + psycopg3 ConnectionPool + HAProxy 3.4 Round-Robin Failover + 3-Node CockroachDB v23.1.28 Raft Cluster (N=3, f=1)
  </text>

  <!-- 1. Clients / Stress Harness -->
  <g filter="url(#sh)">
    <rect x="24" y="130" width="185" height="210" rx="10" fill="#ffffff" stroke="#1e40af" stroke-width="2"/>
    <rect x="24" y="130" width="185" height="38" rx="10" fill="#1e40af"/>
    <rect x="24" y="156" width="185" height="12" fill="#1e40af"/>
    <text x="116" y="154" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#fff">Clients / Load Tests</text>
    <text x="38" y="192" font-family="Segoe UI, Arial, sans-serif" font-size="11.5" font-weight="600" fill="#0f172a">• REST HTTP Clients</text>
    <text x="38" y="214" font-family="Segoe UI, Arial, sans-serif" font-size="11" fill="#475569">• Stress Test 1 (Failover)</text>
    <text x="38" y="234" font-family="Segoe UI, Arial, sans-serif" font-size="11" fill="#475569">• Stress Test 2 (16 Threads)</text>
    <text x="38" y="264" font-family="Consolas, monospace" font-size="10.2" fill="#1e40af">Idempotency-Key: UUID</text>
    <rect x="38" y="280" width="156" height="44" rx="6" fill="#eff6ff" stroke="#bfdbfe"/>
    <text x="116" y="298" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" font-weight="600" fill="#1d4ed8">Safe Client Retries</text>
    <text x="116" y="314" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" fill="#3b82f6">Zero Duplicate Debits</text>
  </g>

  <!-- Arrow Clients -> FastAPI -->
  <line x1="209" y1="235" x2="255" y2="235" stroke="#334155" stroke-width="2.4" marker-end="url(#arr)"/>
  <text x="232" y="224" text-anchor="middle" font-family="Consolas, monospace" font-size="10" fill="#334155">HTTP</text>
  <text x="232" y="252" text-anchor="middle" font-family="Consolas, monospace" font-size="9.5" fill="#64748b">:8000</text>

  <!-- 2. FastAPI + psycopg3 Pool -->
  <g filter="url(#sh)">
    <rect x="260" y="102" width="230" height="270" rx="10" fill="#ffffff" stroke="#0f766e" stroke-width="2"/>
    <rect x="260" y="102" width="230" height="40" rx="10" fill="#0f766e"/>
    <rect x="260" y="130" width="230" height="12" fill="#0f766e"/>
    <text x="375" y="127" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#fff">FastAPI Banking Service</text>

    <text x="276" y="166" font-family="Segoe UI, Arial, sans-serif" font-size="11.5" font-weight="700" fill="#0f172a">app/api.py (REST Endpoints)</text>
    <text x="276" y="185" font-family="Consolas, monospace" font-size="10" fill="#334155">POST /transfers (Idempotent)</text>
    <text x="276" y="201" font-family="Consolas, monospace" font-size="10" fill="#334155">POST /customers, /accounts</text>
    <text x="276" y="217" font-family="Consolas, monospace" font-size="10" fill="#334155">GET  /cluster/status, /audit</text>

    <rect x="274" y="232" width="202" height="124" rx="8" fill="#f0fdfa" stroke="#5eead4"/>
    <text x="286" y="252" font-family="Segoe UI, Arial, sans-serif" font-size="11" font-weight="700" fill="#0f766e">app/db.py Resilience Layer</text>
    <text x="286" y="271" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#134e4a">1. psycopg3 ConnectionPool</text>
    <text x="294" y="286" font-family="Consolas, monospace" font-size="9.5" fill="#0f766e">check_connection + short TTL</text>
    <text x="286" y="305" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#134e4a">2. run_transaction() Retry Loop</text>
    <text x="294" y="320" font-family="Consolas, monospace" font-size="9.5" fill="#0f766e">SQLSTATE 40001 + Exp Backoff</text>
    <text x="294" y="335" font-family="Consolas, monospace" font-size="9.5" fill="#0f766e">OperationalError Failover</text>
    <text x="286" y="350" font-family="Segoe UI, Arial, sans-serif" font-size="10.2" fill="#134e4a">3. Sorted UUID FOR UPDATE</text>
  </g>

  <!-- Arrow FastAPI -> HAProxy -->
  <line x1="490" y1="235" x2="540" y2="235" stroke="#0d9488" stroke-width="2.4" marker-end="url(#arr-teal)"/>
  <text x="515" y="223" text-anchor="middle" font-family="Consolas, monospace" font-size="10" fill="#0f766e">PGWire</text>
  <text x="515" y="252" text-anchor="middle" font-family="Consolas, monospace" font-size="9.5" fill="#0f766e">:26257</text>

  <!-- 3. HAProxy 3.4 Load Balancer -->
  <g filter="url(#sh)">
    <rect x="546" y="130" width="185" height="210" rx="10" fill="#ffffff" stroke="#7c3aed" stroke-width="2"/>
    <rect x="546" y="130" width="185" height="38" rx="10" fill="#7c3aed"/>
    <rect x="546" y="156" width="185" height="12" fill="#7c3aed"/>
    <text x="638" y="154" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#fff">HAProxy 3.4 LB</text>

    <text x="560" y="192" font-family="Segoe UI, Arial, sans-serif" font-size="11" font-weight="700" fill="#1e293b">SQL Proxy (:26257)</text>
    <text x="560" y="210" font-family="Consolas, monospace" font-size="10" fill="#4c1d95">balance roundrobin</text>

    <text x="560" y="236" font-family="Segoe UI, Arial, sans-serif" font-size="11" font-weight="700" fill="#1e293b">Active Health Checks</text>
    <text x="560" y="254" font-family="Consolas, monospace" font-size="9.8" fill="#4c1d95">GET /health?ready=1</text>
    <text x="560" y="270" font-family="Consolas, monospace" font-size="9.8" fill="#4c1d95">inter 2s fall 2 rise 2</text>

    <rect x="560" y="286" width="156" height="38" rx="6" fill="#f5f3ff" stroke="#ddd6fe"/>
    <text x="638" y="302" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="10" font-weight="600" fill="#6d28d9">Stats UI (:8404)</text>
    <text x="638" y="317" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="9.5" fill="#7c3aed">Auto-Evicts Dead Nodes</text>
  </g>

  <!-- Fan-out Arrows HAProxy -> 3 CockroachDB Nodes -->
  <path d="M 731,205 L 775,205 L 775,142 L 806,142" stroke="#334155" stroke-width="2.2" fill="none" marker-end="url(#arr)"/>
  <path d="M 731,235 L 806,235" stroke="#334155" stroke-width="2.2" fill="none" marker-end="url(#arr)"/>
  <path d="M 731,265 L 775,265 L 775,332 L 806,332" stroke="#334155" stroke-width="2.2" fill="none" marker-end="url(#arr)"/>

  <!-- 4. CockroachDB Cluster Container -->
  <rect x="795" y="84" width="302" height="316" rx="12" fill="#fffbeb" stroke="#d97706" stroke-width="2" stroke-dasharray="6,4"/>
  <text x="946" y="103" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="12" font-weight="700" fill="#b45309">
    CockroachDB v23.1.28 Cluster (Raft Quorum = 2/3)
  </text>

  <!-- Node 1 -->
  <g filter="url(#sh)">
    <rect x="812" y="114" width="268" height="72" rx="8" fill="#ffffff" stroke="#d97706" stroke-width="1.8"/>
    <circle cx="832" cy="136" r="7" fill="#16a34a"/>
    <text x="848" y="140" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#0f172a">roach1 (Node 1)</text>
    <text x="848" y="158" font-family="Consolas, monospace" font-size="10" fill="#475569">SQL :26258 | HTTP :8080</text>
    <text x="848" y="174" font-family="Segoe UI, Arial, sans-serif" font-size="9.8" fill="#b45309">SQL Gateway + Raft Replicas + Leaseholders</text>
  </g>

  <!-- Node 2 (Fault Injection Target) -->
  <g filter="url(#sh)">
    <rect x="812" y="204" width="268" height="76" rx="8" fill="#ffffff" stroke="#dc2626" stroke-width="1.8"/>
    <circle cx="832" cy="226" r="7" fill="#dc2626"/>
    <text x="848" y="230" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#0f172a">roach2 (Fault Target)</text>
    <text x="848" y="248" font-family="Consolas, monospace" font-size="10" fill="#475569">SQL :26259 | HTTP :8081</text>
    <text x="848" y="264" font-family="Segoe UI, Arial, sans-serif" font-size="9.8" fill="#dc2626">Killed in Stress Test 1 → Quorum Survives!</text>
  </g>

  <!-- Node 3 -->
  <g filter="url(#sh)">
    <rect x="812" y="298" width="268" height="72" rx="8" fill="#ffffff" stroke="#d97706" stroke-width="1.8"/>
    <circle cx="832" cy="320" r="7" fill="#16a34a"/>
    <text x="848" y="324" font-family="Segoe UI, Arial, sans-serif" font-size="13" font-weight="700" fill="#0f172a">roach3 (Node 3)</text>
    <text x="848" y="342" font-family="Consolas, monospace" font-size="10" fill="#475569">SQL :26260 | HTTP :8082</text>
    <text x="848" y="358" font-family="Segoe UI, Arial, sans-serif" font-size="9.8" fill="#b45309">SQL Gateway + Raft Replicas + Leaseholders</text>
  </g>

  <!-- Raft Gossip / Consensus arrows between nodes -->
  <line x1="1062" y1="186" x2="1062" y2="204" stroke="#d97706" stroke-width="1.8" marker-start="url(#arr-amber)" marker-end="url(#arr-amber)"/>
  <line x1="1062" y1="280" x2="1062" y2="298" stroke="#d97706" stroke-width="1.8" marker-start="url(#arr-amber)" marker-end="url(#arr-amber)"/>

  <!-- Footer Highlight Bar -->
  <rect x="24" y="416" width="1072" height="38" rx="8" fill="#f1f5f9" stroke="#cbd5e1"/>
  <text x="560" y="440" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="11.5" font-weight="600" fill="#1e293b">
    Zero Single Point of Failure in Database Tier • 3× Raft Replication • Serializable ACID Consistency • Automatic Leaseholder Re-Election &amp; Rejoin
  </text>
</svg>'''


def render_svg_to_png(svg_path: Path, png_path: Path, width: int, height: int) -> None:
    """Render an SVG to a crisp high-DPI PNG using headless Microsoft Edge."""
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not edge.exists():
        print(f"[diagrams] Edge not found, skipping PNG rasterization for {svg_path.name}")
        return
    html_tmp = DOCS_DIR / f"_tmp_{svg_path.stem}.html"
    svg_text = svg_path.read_text(encoding="utf-8")
    html_tmp.write_text(
        f"<!doctype html><html><body style='margin:0;padding:0;background:#f8fafc;overflow:hidden'>{svg_text}</body></html>",
        encoding="utf-8",
    )
    try:
        subprocess.run(
            [
                str(edge),
                "--headless=new",
                "--disable-gpu",
                "--force-device-scale-factor=2",
                f"--window-size={width},{height}",
                f"--screenshot={png_path}",
                html_tmp.as_uri(),
            ],
            check=True,
            capture_output=True,
        )
        print(f"[diagrams] Rendered {png_path.name} ({width*2}x{height*2} @2x)")
    finally:
        if html_tmp.exists():
            html_tmp.unlink()


def main() -> None:
    erd_svg = DOCS_DIR / "erd.svg"
    erd_svg.write_text(build_erd_svg(), encoding="utf-8")
    print(f"[diagrams] Wrote {erd_svg}")

    arch_svg = DOCS_DIR / "architecture.svg"
    arch_svg.write_text(build_architecture_svg(), encoding="utf-8")
    print(f"[diagrams] Wrote {arch_svg}")

    render_svg_to_png(erd_svg, DOCS_DIR / "erd.png", 1160, 775)
    render_svg_to_png(arch_svg, DOCS_DIR / "architecture.png", 1120, 470)


if __name__ == "__main__":
    main()
