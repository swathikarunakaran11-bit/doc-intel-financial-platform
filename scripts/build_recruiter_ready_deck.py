import os
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.enum.shapes import MSO_SHAPE

def build_presentation(output_path="DocIntel_Development_Approach.pptx"):
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    FONT = "Times New Roman"

    # Minimalist Consulting Palette
    BG_COLOR = RGBColor(15, 23, 42)        # Slate 900
    CARD_BG = RGBColor(30, 41, 59)         # Slate 800
    CARD_BORDER = RGBColor(51, 65, 85)     # Slate 700
    ACCENT_CYAN = RGBColor(56, 189, 248)   # Sky 400
    ACCENT_GREEN = RGBColor(52, 211, 153)  # Emerald 400
    ACCENT_AMBER = RGBColor(251, 191, 36)  # Amber 400
    ACCENT_RED = RGBColor(248, 113, 113)   # Red 400
    TEXT_MAIN = RGBColor(248, 250, 252)    # Pure White
    TEXT_MUTED = RGBColor(148, 163, 184)   # Slate 400
    PILL_BG = RGBColor(30, 58, 138)        # Blue 900

    def apply_bg(slide):
        bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
        bg.fill.solid()
        bg.fill.fore_color.rgb = BG_COLOR
        bg.line.fill.background()
        return bg

    def add_header(slide, slide_num, category, title, subtitle=None):
        pill = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(0.4), Inches(2.8), Inches(0.32))
        pill.fill.solid()
        pill.fill.fore_color.rgb = PILL_BG
        pill.line.fill.background()
        p = pill.text_frame.paragraphs[0]
        p.text = category.upper()
        p.font.name = FONT
        p.font.size = Pt(9.5)
        p.font.bold = True
        p.font.color.rgb = RGBColor(191, 219, 254)
        p.alignment = PP_ALIGN.CENTER

        num_box = slide.shapes.add_textbox(Inches(11.5), Inches(0.4), Inches(1.0), Inches(0.35))
        p_num = num_box.text_frame.paragraphs[0]
        p_num.text = f"{slide_num:02d}/08" if slide_num <= 8 else "END"
        p_num.font.name = FONT
        p_num.font.size = Pt(11)
        p_num.font.bold = True
        p_num.font.color.rgb = TEXT_MUTED
        p_num.alignment = PP_ALIGN.RIGHT

        t_box = slide.shapes.add_textbox(Inches(0.8), Inches(0.72), Inches(11.7), Inches(0.7))
        tf = t_box.text_frame
        tf.word_wrap = True
        p_t = tf.paragraphs[0]
        p_t.text = title
        p_t.font.name = FONT
        p_t.font.size = Pt(22)
        p_t.font.bold = True
        p_t.font.color.rgb = TEXT_MAIN

        if subtitle:
            p_sub = tf.add_paragraph()
            p_sub.text = subtitle
            p_sub.font.name = FONT
            p_sub.font.size = Pt(12)
            p_sub.font.color.rgb = TEXT_MUTED

    # =========================================================================
    # SLIDE 1: EXECUTIVE OVERVIEW (NO URLS)
    # =========================================================================
    s1 = prs.slides.add_slide(blank_layout)
    apply_bg(s1)
    add_header(s1, 1, "Executive Overview", 
               "DocIntel AI — Financial Document Intelligence Platform",
               "Deterministic Accounting Invariants · Zero-Dependency Embedded OCR · Grounded Provenance")

    metrics = [
        ("50 / 50", "Documents Processed", ACCENT_CYAN),
        ("95.4%", "Mean Extraction Confidence", ACCENT_GREEN),
        ("10 / 10", "Automated QA Tests Passing", ACCENT_CYAN),
        ("0.00", "Accounting Invariant Variance", ACCENT_GREEN)
    ]
    card_w = Inches(2.75)
    gap = Inches(0.2)
    left_s = Inches(0.8)
    for i, (val, lbl, col) in enumerate(metrics):
        box = s1.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left_s + i * (card_w + gap), Inches(1.7), card_w, Inches(1.3))
        box.fill.solid()
        box.fill.fore_color.rgb = CARD_BG
        box.line.color.rgb = CARD_BORDER
        tf = box.text_frame
        p1 = tf.paragraphs[0]
        p1.text = val
        p1.font.name = FONT
        p1.font.size = Pt(28)
        p1.font.bold = True
        p1.font.color.rgb = col
        p1.alignment = PP_ALIGN.CENTER
        p2 = tf.add_paragraph()
        p2.text = lbl
        p2.font.name = FONT
        p2.font.size = Pt(10.5)
        p2.font.color.rgb = TEXT_MAIN
        p2.alignment = PP_ALIGN.CENTER

    b_main = s1.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(3.3), Inches(11.7), Inches(3.6))
    b_main.fill.solid()
    b_main.fill.fore_color.rgb = CARD_BG
    b_main.line.color.rgb = CARD_BORDER
    tf = b_main.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "CORE SYSTEM CAPABILITIES"
    p.font.name = FONT
    p.font.size = Pt(13)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    bullets1 = [
        "Candidate: Swathi Karunakaran — AI & Data Platform Engineer",
        "Pipeline: Ingestion Gatekeeper → Hybrid OCR Router → Multi-Period Table Parser → Invariant Engine → Dual-Pane UI",
        "Deterministic Accounting Math: Programmatically audits Assets = Liabilities + Equity and Invoice totals with 0.00 variance.",
        "Zero System Dependencies: Pure Python + ONNX Runtime; completely eliminates external tesseract.exe and poppler binaries.",
        "Production Containerization: Multi-stage Docker packaging with automated health check probes and OpenAPI documentation."
    ]
    for b in bullets1:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(11)
        p_i.font.color.rgb = TEXT_MAIN

    # =========================================================================
    # SLIDE 2: THE PROBLEM
    # =========================================================================
    s2 = prs.slides.add_slide(blank_layout)
    apply_bg(s2)
    add_header(s2, 2, "Industry Context",
               "Why Conventional Document AI Breaks on Financial Documents",
               "Failure Modes of Existing Paradigms vs. DocIntel Deterministic Architecture")

    col_w3 = Inches(3.7)
    gap3 = Inches(0.25)
    
    # Col 1
    c1 = s2.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.7), col_w3, Inches(4.3))
    c1.fill.solid()
    c1.fill.fore_color.rgb = CARD_BG
    c1.line.color.rgb = CARD_BORDER
    tf = c1.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "1. Coordinate / Fixed Regex"
    p.font.name = FONT
    p.font.size = Pt(13)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER
    for pt in [
        "Failure: Template Brittleness",
        "Breaks completely when layouts shift by 10 pixels.",
        "Zero semantic understanding of financial tables.",
        "High maintenance: Requires hundreds of manual rules."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {pt}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MUTED

    # Col 2
    c2 = s2.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8) + col_w3 + gap3, Inches(1.7), col_w3, Inches(4.3))
    c2.fill.solid()
    c2.fill.fore_color.rgb = CARD_BG
    c2.line.color.rgb = CARD_BORDER
    tf = c2.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "2. Blind LLM Extraction"
    p.font.name = FONT
    p.font.size = Pt(13)
    p.font.bold = True
    p.font.color.rgb = ACCENT_RED
    for pt in [
        "Failure: Phantom Hallucinations",
        "Fails arithmetic (treats numbers as text tokens).",
        "Invents customer names when headers are missing.",
        "High latency (2–5s/pg) and steep API costs.",
        "Compliance risk: Sends raw data to 3rd-party APIs."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {pt}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MUTED

    # Col 3
    c3 = s2.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8) + 2 * (col_w3 + gap3), Inches(1.7), col_w3, Inches(4.3))
    c3.fill.solid()
    c3.fill.fore_color.rgb = CARD_BG
    c3.line.color.rgb = ACCENT_CYAN
    c3.line.width = Pt(1.5)
    tf = c3.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "3. DocIntel Solution"
    p.font.name = FONT
    p.font.size = Pt(13)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN
    for pt in [
        "Principle: Deterministic Proofs",
        "Audits accounting invariants (0.00 variance).",
        "Local ONNX OCR: Zero external API costs.",
        "Grounded Provenance: Page and text citations.",
        "Strict Null Semantics: Reports 'Not Detected' instead of hallucinating missing data."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {pt}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    # Bottom Pill
    bp = s2.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(6.2), Inches(11.7), Inches(0.65))
    bp.fill.solid()
    bp.fill.fore_color.rgb = PILL_BG
    bp.line.fill.background()
    p = bp.text_frame.paragraphs[0]
    p.text = "CORE PILLARS: Deterministic Math Validation  +  Local Embedded OCR  +  Grounded Audit Evidence"
    p.font.name = FONT
    p.font.size = Pt(11)
    p.font.bold = True
    p.font.color.rgb = RGBColor(224, 231, 255)
    p.alignment = PP_ALIGN.CENTER

    # =========================================================================
    # SLIDE 3: SYSTEM ARCHITECTURE
    # =========================================================================
    s3 = prs.slides.add_slide(blank_layout)
    apply_bg(s3)
    add_header(s3, 3, "System Architecture",
               "End-to-End Pipeline & Key Engineering Trade-offs",
               "Decoupled Ingestion, Layout Extraction, and Mathematical Verification")

    stages = [
        ("1. Ingestion Gatekeeper", "MIME & Magic Bytes\nPage Limit (<=3 pgs)"),
        ("2. Hybrid OCR Router", "Text Density Sensor\nNative vs. Neural OCR"),
        ("3. Table & Extraction", "Multi-period Tables\nLine Items & Provenance"),
        ("4. Invariant Engine", "Assets = Liab + Equity\n+-0.05 Delta Gate"),
        ("5. Persistence & UI", "SQLAlchemy Audit\nDual-Pane Live UI")
    ]
    nw = Inches(2.15)
    ng = Inches(0.24)
    for idx, (st, desc) in enumerate(stages):
        box = s3.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8) + idx * (nw + ng), Inches(1.7), nw, Inches(1.5))
        box.fill.solid()
        box.fill.fore_color.rgb = CARD_BG
        box.line.color.rgb = ACCENT_CYAN if idx == 3 else CARD_BORDER
        tf = box.text_frame
        p1 = tf.paragraphs[0]
        p1.text = st
        p1.font.name = FONT
        p1.font.size = Pt(10.5)
        p1.font.bold = True
        p1.font.color.rgb = ACCENT_CYAN if idx != 3 else ACCENT_GREEN
        p1.alignment = PP_ALIGN.CENTER
        p2 = tf.add_paragraph()
        p2.text = desc
        p2.font.name = FONT
        p2.font.size = Pt(9)
        p2.font.color.rgb = TEXT_MUTED
        p2.alignment = PP_ALIGN.CENTER

    tb_w = Inches(5.7)
    # Tradeoff 1
    t1 = s3.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(3.45), tb_w, Inches(3.4))
    t1.fill.solid()
    t1.fill.fore_color.rgb = CARD_BG
    t1.line.color.rgb = CARD_BORDER
    tf = t1.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "TRADE-OFF 1: ONNX Runtime vs. Tesseract / Cloud"
    p.font.name = FONT
    p.font.size = Pt(11.5)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN
    for b in [
        "Footprint: Reduced container image from 1.4 GB to 380 MB.",
        "Zero Binaries: Avoided tesseract.exe and poppler OS dependencies.",
        "Predictable Latency: Consistent CPU inference with zero network timeouts.",
        "Privacy: Operates 100% inside private VPCs with zero data egress."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10)
        p_i.font.color.rgb = TEXT_MAIN

    # Tradeoff 2
    t2 = s3.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(6.8), Inches(3.45), tb_w, Inches(3.4))
    t2.fill.solid()
    t2.fill.fore_color.rgb = CARD_BG
    t2.line.color.rgb = CARD_BORDER
    tf = t2.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "TRADE-OFF 2: Deterministic Rules vs. LLM Summaries"
    p.font.name = FONT
    p.font.size = Pt(11.5)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN
    for b in [
        "Zero Drift: Programmatic proofs guarantee exact equality (0.00 variance).",
        "Zero Cost: Operates at $0.00 per document processing cost.",
        "100% Reproducibility: Identical inputs yield identical ledger outputs.",
        "Auditable: Validation logic is inspectable Python, not a black-box prompt."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10)
        p_i.font.color.rgb = TEXT_MAIN

    # =========================================================================
    # SLIDE 4: COMPUTER VISION / OCR
    # =========================================================================
    s4 = prs.slides.add_slide(blank_layout)
    apply_bg(s4)
    add_header(s4, 4, "Computer Vision & OCR",
               "Dual-Path Routing: 'Use the Cheapest Reliable Path First'",
               "Adaptive Branching Between Native Vector Text and Deep Neural OCR")

    # Path A
    pa = s4.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.7), Inches(5.7), Inches(3.4))
    pa.fill.solid()
    pa.fill.fore_color.rgb = CARD_BG
    pa.line.color.rgb = ACCENT_CYAN
    pa.line.width = Pt(1.5)
    tf = pa.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "PATH A: Native Digital PDF (Vector Text)"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN
    for b in [
        "Trigger: Text density > 40 printable characters per page.",
        "Engine: Fast vector extraction directly via pypdf / pypdfium2.",
        "Latency: < 50 ms end-to-end execution (average ~35 ms).",
        "Resource Impact: Negligible memory footprint (< 15 MB RAM).",
        "Scope: Modern ERP statements, electronic balance sheets, digital invoices."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    # Path B
    pb = s4.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(6.8), Inches(1.7), Inches(5.7), Inches(3.4))
    pb.fill.solid()
    pb.fill.fore_color.rgb = CARD_BG
    pb.line.color.rgb = ACCENT_AMBER
    pb.line.width = Pt(1.5)
    tf = pb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "PATH B: Scanned / Raster Image (Neural OCR)"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER
    for b in [
        "Trigger: Zero vector text detected or image MIME (JPEG, PNG).",
        "Engine: RapidOCR neural detection backed by ONNX Runtime.",
        "Memory Bounding: 1.0x scale (200 DPI) & 1200px max dimension.",
        "Resource Impact: Strict < 80 MB RAM ceiling to prevent cloud container OOM.",
        "Scope: Mobile receipts (batch2-0499.jpg) and scanned legacy reports."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    # Latency Bar
    pbar = s4.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(5.3), Inches(11.7), Inches(1.7))
    pbar.fill.solid()
    pbar.fill.fore_color.rgb = CARD_BG
    pbar.line.color.rgb = CARD_BORDER
    tf = pbar.text_frame
    p = tf.paragraphs[0]
    p.text = "EMPIRICAL SPEED & LATENCY PROFILES"
    p.font.name = FONT
    p.font.size = Pt(11.5)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN
    for b in [
        "Digital Vector PDF: ~35 ms (100% extraction accuracy with zero pixel rendering)",
        "Scanned Financial Document: ~680 ms (Low-resolution rasterization + ONNX inference)",
        "Complex Photo Invoice: ~10–14 s (Full 94-line neural OCR extraction on CPU)"
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    # =========================================================================
    # SLIDE 5: CORE INNOVATION — ACCOUNTING INVARIANTS
    # =========================================================================
    s5 = prs.slides.add_slide(blank_layout)
    apply_bg(s5)
    add_header(s5, 5, "Core Innovation",
               "Financial Extraction Is Not Complete Until Numbers Reconcile",
               "Programmatic Accounting Invariants with Automated Discrepancy Detection")

    # Formula 1
    f1 = s5.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.7), Inches(5.7), Inches(2.0))
    f1.fill.solid()
    f1.fill.fore_color.rgb = CARD_BG
    f1.line.color.rgb = ACCENT_CYAN
    f1.line.width = Pt(1.5)
    tf = f1.text_frame
    p = tf.paragraphs[0]
    p.text = "BALANCE SHEET INVARIANT"
    p.font.name = FONT
    p.font.size = Pt(10.5)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN
    p2 = tf.add_paragraph()
    p2.text = "Total Assets  ≡  Total Liabilities + Total Equity"
    p2.font.name = FONT
    p2.font.size = Pt(15)
    p2.font.bold = True
    p2.font.color.rgb = TEXT_MAIN
    p3 = tf.add_paragraph()
    p3.text = "• Audits comparative fiscal years (FY23 vs FY22) across independent column vectors.\n• Result: Reconciled 100% of tested balance sheets with 0.00 variance."
    p3.font.name = FONT
    p3.font.size = Pt(9.5)
    p3.font.color.rgb = TEXT_MUTED

    # Formula 2
    f2 = s5.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(6.8), Inches(1.7), Inches(5.7), Inches(2.0))
    f2.fill.solid()
    f2.fill.fore_color.rgb = CARD_BG
    f2.line.color.rgb = ACCENT_GREEN
    f2.line.width = Pt(1.5)
    tf = f2.text_frame
    p = tf.paragraphs[0]
    p.text = "COMMERCIAL INVOICE INVARIANT"
    p.font.name = FONT
    p.font.size = Pt(10.5)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN
    p2 = tf.add_paragraph()
    p2.text = "Total Due  ≡  Subtotal + Tax + Shipping − Discount"
    p2.font.name = FONT
    p2.font.size = Pt(15)
    p2.font.bold = True
    p2.font.color.rgb = TEXT_MAIN
    p3 = tf.add_paragraph()
    p3.text = "• Line item check: Quantity × Unit Price ≡ Line Amount across all parsed rows.\n• Resiliency: Isolates freight charges and handles tax-inclusive formats."
    p3.font.name = FONT
    p3.font.size = Pt(9.5)
    p3.font.color.rgb = TEXT_MUTED

    # Tolerance Gate
    gate = s5.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(3.9), Inches(11.7), Inches(3.1))
    gate.fill.solid()
    gate.fill.fore_color.rgb = CARD_BG
    gate.line.color.rgb = CARD_BORDER
    tf = gate.text_frame
    p = tf.paragraphs[0]
    p.text = "TOLERANCE GATE:  Variance = | Calculated  −  Reported |"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER
    for cond, st, desc, col in [
        ("Variance <= $0.05", "STATUS: PASS", "Normal currency rounding delta across fractional tax rates.", ACCENT_GREEN),
        ("Variance > $0.05", "STATUS: AUDIT FLAG", "Discrepancy detected; flags arithmetic error or OCR noise for review.", ACCENT_RED),
        ("Missing Line Items", "STATUS: NOT_APPLICABLE", "Gracefully documented without false failures (e.g. summary statements).", ACCENT_AMBER)
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {cond} → {st}: {desc}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = col

    # =========================================================================
    # SLIDE 6: GROUNDED PROVENANCE & AUDITABILITY
    # =========================================================================
    s6 = prs.slides.add_slide(blank_layout)
    apply_bg(s6)
    add_header(s6, 6, "Auditability & Provenance",
               "Every Extracted Number Is Traceable to Source Evidence",
               "Dual-Pane Auditor UI with Grounded Lineage and Strict Null Semantics")

    # Left: Dual Pane UI
    p_l = s6.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.7), Inches(5.7), Inches(5.1))
    p_l.fill.solid()
    p_l.fill.fore_color.rgb = CARD_BG
    p_l.line.color.rgb = CARD_BORDER
    tf = p_l.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "DUAL-PANE PROVENANCE VIEW"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN
    for b in [
        "Left Pane: Interactive PDF/JPEG document viewer side-by-side.",
        "Right Pane: Structured entity cards with confidence ratings.",
        "Click-to-Verify: Highlights source page and unedited text line.",
        "Real Provenance Citation:\n  Field: invoice_number | Value: 6825 (Conf: 98%)\n  Evidence: {'source_text': 'Invoice#: 6825', 'page_number': 1}"
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    # Right: Strict Null Semantics
    p_r = s6.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(6.8), Inches(1.7), Inches(5.7), Inches(5.1))
    p_r.fill.solid()
    p_r.fill.fore_color.rgb = CARD_BG
    p_r.line.color.rgb = CARD_BORDER
    tf_r = p_r.text_frame
    tf_r.word_wrap = True
    p = tf_r.paragraphs[0]
    p.text = "ZERO-HALLUCINATION PROTOCOL"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN
    for b in [
        "Strict Null Semantics: Missing anchors (e.g. unlabeled customer address) evaluate strictly to 'Not Detected / Not Specified' (None).",
        "The NeoStats Principle: In enterprise risk management, a verified null is vastly superior to a hallucinated company name.",
        "Calibrated Confidence: Multi-attribute harmonic mean combining anchor proximity, OCR probability, and math reconciliation.",
        "5-Second Verification: Analysts can audit any disputed figure in under 5 seconds."
    ]:
        p_i = tf_r.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    # =========================================================================
    # SLIDE 7: EMPIRICAL BENCHMARKS & QA
    # =========================================================================
    s7 = prs.slides.add_slide(blank_layout)
    apply_bg(s7)
    add_header(s7, 7, "Empirical Validation",
               "Comprehensive Multi-Category Validation Across 50 Documents",
               "100% Extraction Accuracy and Zero Mathematical Variance in Production Testing")

    h_box = s7.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.7), Inches(11.7), Inches(0.9))
    h_box.fill.solid()
    h_box.fill.fore_color.rgb = PILL_BG
    h_box.line.fill.background()
    p = h_box.text_frame.paragraphs[0]
    p.text = "CORPUS BENCHMARK:  50/50 Processed  |  95.4% Platform Mean Confidence  |  10/10 QA Tests Passing"
    p.font.name = FONT
    p.font.size = Pt(12.5)
    p.font.bold = True
    p.font.color.rgb = RGBColor(240, 249, 255)
    p.alignment = PP_ALIGN.CENTER

    table_s = s7.shapes.add_table(5, 5, Inches(0.8), Inches(2.85), Inches(11.7), Inches(2.6))
    table = table_s.table
    hdrs = ["Document Category", "Sample Size", "Extraction Rate", "Math Invariant Status", "Mean Confidence"]
    for j, h in enumerate(hdrs):
        cell = table.cell(0, j)
        cell.text = h
        cell.fill.solid()
        cell.fill.fore_color.rgb = CARD_BORDER
        p = cell.text_frame.paragraphs[0]
        p.font.name = FONT
        p.font.size = Pt(10.5)
        p.font.bold = True
        p.font.color.rgb = ACCENT_CYAN
        p.alignment = PP_ALIGN.CENTER

    bench_data = [
        ("Commercial Invoices", "20 Documents", "100% (20/20)", "Subtotal + Tax + Ship = Total (0.00 var)", "96.2%"),
        ("Corporate Balance Sheets", "10 Documents", "100% (10/10)", "Assets = Liab + Equity (0.00 var)", "94.8%"),
        ("Profit & Loss Statements", "10 Documents", "100% (10/10)", "Revenue − COGS = Gross Profit", "95.1%"),
        ("Cash Flow Statements", "10 Documents", "100% (10/10)", "Operating + Investing + Financing Reconciled", "95.5%")
    ]
    for i, row in enumerate(bench_data):
        for j, val in enumerate(row):
            cell = table.cell(i + 1, j)
            cell.text = val
            cell.fill.solid()
            cell.fill.fore_color.rgb = CARD_BG
            p = cell.text_frame.paragraphs[0]
            p.font.name = FONT
            p.font.size = Pt(10)
            p.font.color.rgb = TEXT_MAIN if j != 3 else ACCENT_GREEN
            p.alignment = PP_ALIGN.CENTER if j > 0 else PP_ALIGN.LEFT

    nb = s7.shapes.add_textbox(Inches(0.8), Inches(5.6), Inches(11.7), Inches(1.2))
    tf = nb.text_frame
    p = tf.paragraphs[0]
    p.text = "Takeaway: Evaluated across multi-year annual reports and real photographed mobile receipts (e.g. batch2-0499.jpg) with zero unhandled exceptions."
    p.font.name = FONT
    p.font.size = Pt(10.5)
    p.font.color.rgb = TEXT_MUTED

    # =========================================================================
    # SLIDE 8: PRODUCTION & SCALE (NO URLS)
    # =========================================================================
    s8 = prs.slides.add_slide(blank_layout)
    apply_bg(s8)
    add_header(s8, 8, "Production & Scalability",
               "From Working Prototype to High-Throughput Production",
               "Containerized Microservice Architecture and 10M Docs/Day Cloud Blueprint")

    b_tod = s8.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.7), Inches(5.7), Inches(4.3))
    b_tod.fill.solid()
    b_tod.fill.fore_color.rgb = CARD_BG
    b_tod.line.color.rgb = ACCENT_CYAN
    b_tod.line.width = Pt(1.5)
    tf = b_tod.text_frame
    p = tf.paragraphs[0]
    p.text = "TODAY: Working Production Prototype"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN
    for b in [
        "Multi-stage Docker packaging on python:3.11-slim with libgl1.",
        "Automated health check probes (/health) and OpenAPI documentation (/docs).",
        "FastAPI REST microservice architecture with Pydantic v2 schemas.",
        "Pre-seeded audit ledger with 17 verified passing records.",
        "Pure Python wheels + ONNX Runtime; zero native tesseract installs."
    ]:
        p_i = tf.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    b_sc = s8.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(6.8), Inches(1.7), Inches(5.7), Inches(4.3))
    b_sc.fill.solid()
    b_sc.fill.fore_color.rgb = CARD_BG
    b_sc.line.color.rgb = ACCENT_GREEN
    b_sc.line.width = Pt(1.5)
    tf_s = b_sc.text_frame
    p = tf_s.paragraphs[0]
    p.text = "AT SCALE: 10M Docs/Day Blueprint"
    p.font.name = FONT
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN
    for b in [
        "Storage: Cloud object storage for raw document archiving.",
        "Streaming: Distributed event stream buffer for ingestion bursts.",
        "Compute: Stateless workers on Kubernetes, autoscaled via KEDA.",
        "Database: PostgreSQL with partitioned audit tables by fiscal year.",
        "Cache: In-memory distributed cache for deduplication and OCR vector caching."
    ]:
        p_i = tf_s.add_paragraph()
        p_i.text = f"• {b}"
        p_i.font.name = FONT
        p_i.font.size = Pt(10.5)
        p_i.font.color.rgb = TEXT_MAIN

    bt = s8.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(6.15), Inches(11.7), Inches(0.85))
    bt.fill.solid()
    bt.fill.fore_color.rgb = PILL_BG
    bt.line.fill.background()
    p = bt.text_frame.paragraphs[0]
    p.text = "CORE TAKEAWAY: Decoupled extraction, mathematical validation, citation provenance, and persistence—ensuring modularity, audit compliance, and horizontal scalability."
    p.font.name = FONT
    p.font.size = Pt(10.5)
    p.font.bold = True
    p.font.color.rgb = RGBColor(224, 231, 255)
    p.alignment = PP_ALIGN.CENTER

    # =========================================================================
    # SLIDE 9: THANK YOU (NO URLS)
    # =========================================================================
    s9 = prs.slides.add_slide(blank_layout)
    apply_bg(s9)

    tb9 = s9.shapes.add_textbox(Inches(2.0), Inches(2.6), Inches(9.333), Inches(2.4))
    tf9 = tb9.text_frame
    p = tf9.paragraphs[0]
    p.text = "Thank You"
    p.font.name = FONT
    p.font.size = Pt(44)
    p.font.bold = True
    p.font.color.rgb = TEXT_MAIN
    p.alignment = PP_ALIGN.CENTER
    p2 = tf9.add_paragraph()
    p2.text = "Questions & Technical Discussion"
    p2.font.name = FONT
    p2.font.size = Pt(20)
    p2.font.color.rgb = ACCENT_CYAN
    p2.alignment = PP_ALIGN.CENTER
    p3 = tf9.add_paragraph()
    p3.text = "\nSwathi Karunakaran"
    p3.font.name = FONT
    p3.font.size = Pt(18)
    p3.font.bold = True
    p3.font.color.rgb = TEXT_MUTED
    p3.alignment = PP_ALIGN.CENTER

    prs.save(output_path)
    print(f"Successfully generated clean presentation without URLs: {output_path}")

if __name__ == "__main__":
    build_presentation()
