# RANONG RAKTAI AI 2.0 — Cloud Deployment
# Dockerfile สำหรับ Render (ติดตั้ง Tesseract OCR + Thai language)
# Security: Non-root runtime user, least-privilege filesystem

FROM python:3.12-slim

# ติดตั้ง Tesseract OCR + ภาษาไทย + อังกฤษ
# หมายเหตุ: Debian Bookworm เปลี่ยนชื่อ libgl1-mesa-glx → libgl1
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-tha \
        tesseract-ocr-eng \
        libgl1 \
        libglib2.0-0 \
        fonts-thai-tlwg \
    && rm -rf /var/lib/apt/lists/*

# ตั้งค่า working directory
WORKDIR /app

# คัดลอก requirements และติดตั้ง dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# คัดลอก source code — ทั้ง modules เดิมและใหม่
COPY server.py .
COPY lab_models.py .
COPY lab_extractor.py .
COPY lab_rules.py .
COPY clinical_analyzer.py .
COPY lab_tracker.py .
COPY clinical_reports.py .
COPY medication_review.py .
COPY line_bot_enhancer.py .
COPY lab_alert.py .
COPY physician_approval.py .
COPY alert_delivery.py .
COPY patient_identity.py .
COPY ocr_safety.py .
COPY health_check.py .
COPY audit_trail.py .
COPY dashboard.py .
COPY ocr_review.py .
COPY lab_dashboard.py .
COPY line_patient_assistant.py .
COPY document_workflow.py .
COPY patient_hn_registry.py .
COPY quarterly_compare.py .
COPY vendor_registry.py .
COPY monitoring_schedule.py .
COPY nephrology_kpi.py .
COPY patient_master_registry.py .
COPY import_dialysis_excel.py .
COPY database.py .
COPY lab_intelligence_agent.py .
COPY utils.py .
COPY treatment_tracker.py .
COPY ckd_knowledge.py .
COPY patient_summary_agent.py .
COPY patient_link_code.py .
COPY appointment_reminder.py .

# Phase A-F: Clinical Intelligence Platform 2.0
COPY clinical_dashboard.py .
COPY auto_report.py .
COPY ckd_progression.py .
COPY nephrology_drug_db.py .
COPY liff_app.py .

# V4.0: Platform modules
COPY event_logger.py .
COPY backup_manager.py .
COPY approval_workflow.py .
COPY rbac.py .
COPY policy_engine.py .
COPY scheduled_jobs.py .

# V5.0: Multi-Agent + Conversational + No-Code Workflow
COPY agent_orchestrator.py .
COPY thai_intent_parser.py .
COPY workflow_engine.py .
COPY workflow_ui.py .
COPY v5_integration.py .

# Google Integration + Finance + Monitoring modules
COPY google_drive_sync.py .
COPY google_sheets_sync.py .
COPY gmail_report.py .
COPY invoice_parser.py .
COPY expense_tracker.py .
COPY dead_letter.py .
COPY system_monitor.py .

# Clinical Analytics + Scheduling modules
COPY auto_weekly_report.py .
COPY dialysis_adequacy.py .
COPY epo_response_tracker.py .
COPY hd_schedule_reminder.py .
COPY ckd_staging.py .

# HD Smart Monitoring Module (Phase 1)
COPY hd_module/ ./hd_module/

# Dialysis seed data (one-time import 141 patients)
COPY dialysis_seed_data.json .

# Rich Menu icons (Staff/Patient/Sub + legacy v2)
COPY rich_menu_v2.png .
COPY rich_menu_staff.png .
COPY rich_menu_patient.png .
COPY rich_menu_sub.png .

# สร้าง non-root user สำหรับ runtime
RUN groupadd -r appuser && \
    useradd -r -g appuser -d /app -s /sbin/nologin appuser

# สร้างโฟลเดอร์ชั่วคราวที่ appuser เข้าถึงได้
RUN mkdir -p /tmp/ranong_raktai/logs && \
    chown -R appuser:appuser /tmp/ranong_raktai && \
    chown -R appuser:appuser /app

# Switch to non-root user
USER appuser

# Expose port (Render กำหนด PORT ผ่าน env)
EXPOSE 10000

# รัน Gunicorn (ใช้ PORT จาก Render ENV, fallback 10000)
# --threads 4: รองรับพยาบาลหลายคนพร้อมกัน — งานช้า (OCR รูป) ไม่บล็อกคำขออื่น
# เสถียรภาพ (24 พ.ย. 2569 — 502 ตอนพยาบาลใช้พร้อมกัน):
# --max-requests: รีไซเคิล worker เป็นระยะ ล้าง memory ที่ค่อย ๆ บวมจากงานรูป/PDF/Excel
#   บทเรียน 24 พ.ย. (คืนนั้น): ค่า 300/60 ต่ำเกินไป — health check ของ Render ทุก 5 วิ (720 คำขอ/ชม.) + แดชบอร์ด
#   รีเฟรชทุก 15 วิ นับเป็นคำขอทั้งหมด → worker รีสตาร์ททุก ~10–20 นาที และ 2 ตัวมักครบพร้อมกัน (jitter 60 ไม่พอ)
#   worker ใหม่ใช้เวลาบูต ~20–30 วิ (import + migration) → ช่วงนั้นไม่มีใครรับคำขอ = 502 ที่พยาบาลเจอ
#   แก้: 4000 ± 2000 → รีสตาร์ทราวทุก 3–8 ชม. ต่อ worker และแทบไม่มีทางชนกัน (memory จริงอยู่ 40–55% ไม่ต้องรีไซเคิลถี่)
# --worker-tmp-dir /dev/shm: heartbeat บน RAM — กัน worker โดนมองว่าค้างเพราะดิสก์ช้า
# 25 พ.ย. 2569 (502 ตอน 06:12/07:12 — health check ตอบไม่ทัน 5 วิ ขณะ thread ทั้ง 8 ถูกใช้หมด):
# --threads 8 → รับพร้อมกัน 16 คำขอ: แดชบอร์ด 4-5 เครื่อง + หน้ารอบฟอก + webhook รูป ไม่ทำให้ /health/live รอคิว
# PGOPTIONS statement_timeout 30 วิ → คำสั่ง DB ที่ค้าง (lock/ช้า) ถูกตัดและคืน thread แทนที่จะค้างไม่มีกำหนด
# 25 พ.ย. 2569 กลางวัน (OOM >512 MB 9 ครั้ง 08:39–17:50 หลัง DB อัปเกรดแล้ว — คอขวดย้ายจาก DB มาที่ RAM):
#   สาเหตุร่วม: (1) max-requests 4000 ทำให้ worker อยู่นานหลายชั่วโมง memory ที่บวมจากงานรูป/PDF/ดัชนีเอกสาร
#   ไม่ถูกล้างเหมือนตอน 300 (2) glibc malloc สร้าง arena ต่อ thread → RSS ขึ้นเป็นขั้นบันไดและไม่คืน
#   แก้: MALLOC_ARENA_MAX=2 (วิธีมาตรฐานของ gunicorn หลาย thread ใน container; RSS ลด 30–50%)
#        max-requests 1200 ± 400 → รีไซเคิลราวทุก 1–2 ชม. แบบเหลื่อมกัน (บูต ~9 วิ อีก worker ยังรับคำขออยู่ → ไม่ 502)
#        threads 8 → 6 ต่อ worker (12 พร้อมกัน พอสำหรับ 4–6 เครื่อง เพราะ DB 0.5 CPU ไม่ต่อคิวแล้ว)
#   web service อัปเกรดเป็น 1c-2g (19:41) — ค่านี้คือกันไม่ให้บวมตั้งแต่ต้น ไม่ใช่พึ่ง RAM อย่างเดียว
# 3 ธ.ค. 2569 (502 ตอน 08:17 / 12:52 · แพทย์อนุมัติแก้ 3 ชั้น — ชั้น 3): lock_timeout 8 วิ
#   คำสั่งที่ "รอคิว lock" (เช่น DDL ชนกัน / ALTER ตอนบูตชนคำขออ่าน) ยอมแพ้ใน 8 วิ แล้วคืนเธรด
#   แทนการรอถึง statement_timeout 30 วิ — คำขอนั้นได้ error ให้ลองใหม่ ไม่ลากทั้งเครื่องจน health check ล้ม
ENV PGOPTIONS="-c statement_timeout=30000 -c lock_timeout=8000"
ENV MALLOC_ARENA_MAX=2
# 3 ธ.ค. 2569 (แพทย์อนุมัติข้อ 1): access log ต่อท้ายเวลาที่ใช้ของคำขอ (วินาที) + pid ของ worker
#   รูปแบบเดิมทุกช่อง + " 0.123s pid=8" → ครั้งหน้าค้นหาคำขอที่ช้าได้ทันที (ไม่ต้องเดาจากเวลาใน log)
CMD gunicorn server:app --bind "0.0.0.0:${PORT:-10000}" --workers 2 --threads 6 --timeout 120 \
    --max-requests 1200 --max-requests-jitter 400 --worker-tmp-dir /dev/shm --access-logfile - \
    --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" %(L)ss pid=%(p)s'
