import gc
from io import BytesIO
from threading import Lock
from typing import List, Dict, Any, Optional

from PIL import Image

from backend.app.core.config import settings
from backend.app.core.logging import logger


class OCRProcessingError(Exception):
    """Raised when PDF/image OCR fails in a non-recoverable manner."""

    def __init__(self, message: str, code: str = "OCR_PROCESSING_ERROR", status_code: int = 422):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class OCRService:
    _rapidocr_lock = Lock()
    _rapidocr_engine: Optional[Any] = None

    @classmethod
    def _get_rapidocr_engine(cls):
        """Lazily initialize and reuse a single CPU-tuned RapidOCR ONNX instance to keep RAM under 512 MB."""
        if cls._rapidocr_engine is not None:
            return cls._rapidocr_engine
        with cls._rapidocr_lock:
            if cls._rapidocr_engine is None:
                import importlib
                import onnxruntime as ort
                from rapidocr_onnxruntime import RapidOCR

                def _single_thread_options():
                    opt = ort.SessionOptions()
                    opt.intra_op_num_threads = 1
                    opt.inter_op_num_threads = 1
                    for key in ("session.intra_op.allow_spinning", "session.inter_op.allow_spinning"):
                        try:
                            opt.add_session_config_entry(key, "0")
                        except Exception:
                            pass
                    return opt

                patched = []
                for mod_name in (
                    "rapidocr_onnxruntime.utils",
                    "rapidocr_onnxruntime.utils.infer_engine",
                ):
                    try:
                        mod = importlib.import_module(mod_name)
                        if hasattr(mod, "SessionOptions"):
                            patched.append((mod, mod.SessionOptions))
                            mod.SessionOptions = _single_thread_options
                    except Exception:
                        pass

                try:
                    last_exc = None
                    for kwargs in (
                        {
                            "use_angle_cls": False,
                            "intra_op_num_threads": 1,
                            "inter_op_num_threads": 1,
                            "det_limit_type": "max",
                            "det_limit_side_len": 960,
                        },
                        {
                            "use_angle_cls": False,
                            "det_model_path": "",
                            "det_limit_type": "max",
                            "det_limit_side_len": 960,
                        },
                        {},
                    ):
                        try:
                            cls._rapidocr_engine = RapidOCR(**kwargs)
                            break
                        except Exception as exc:
                            last_exc = exc
                    if cls._rapidocr_engine is None and last_exc is not None:
                        raise last_exc
                finally:
                    for mod, orig in patched:
                        mod.SessionOptions = orig

                logger.info("Initialized singleton single-thread RapidOCR ONNX engine.")
        return cls._rapidocr_engine

    @classmethod
    def prewarm(cls) -> None:
        """Warm up RapidOCR ONNX session in the background so first upload avoids cold initialization."""
        try:
            cls._get_rapidocr_engine()
        except Exception as exc:
            logger.warning(f"RapidOCR prewarm skipped: {exc}")

    @staticmethod
    def _invoke_rapidocr(engine: Any, img_np: Any):
        """Invoke RapidOCR without text-angle classification when supported for 2x+ CPU speedup."""
        try:
            return engine(img_np, use_cls=False)
        except TypeError:
            return engine(img_np)

    @staticmethod
    def _extract_native_pdf_text(content: bytes, filename: str = "") -> List[Dict[str, Any]]:
        """
        Tier 1: Extract embedded PDF text via pypdfium2 first (with pypdf fallback),
        capped at MAX_PAGE_LIMIT pages with immediate buffer release.
        """
        pages_data: List[Dict[str, Any]] = []
        max_pages = max(1, settings.MAX_PAGE_LIMIT)
        pdf = None
        try:
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(content)
            num_pages = min(len(pdf), max_pages)
            for idx in range(num_pages):
                page = None
                textpage = None
                try:
                    page = pdf[idx]
                    textpage = page.get_textpage()
                    raw_text = textpage.get_text_range() or ""
                    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
                    pages_data.append({
                        "page_number": idx + 1,
                        "text": raw_text.strip(),
                        "lines": lines,
                        "ocr_applied": False,
                        "ocr_confidence": 0.99 if raw_text.strip() else 0.0,
                    })
                finally:
                    if textpage is not None:
                        try:
                            textpage.close()
                        except Exception:
                            pass
                    if page is not None:
                        try:
                            page.close()
                        except Exception:
                            pass
            logger.info(f"Extracted native PDF text via pypdfium2 from {len(pages_data)} pages of {filename}")
            return pages_data
        except Exception as pdfium_err:
            logger.warning(f"pypdfium2 native text extraction failed for {filename}, trying pypdf: {pdfium_err}")
        finally:
            if pdf is not None:
                try:
                    pdf.close()
                except Exception:
                    pass
            gc.collect()

        try:
            from pypdf import PdfReader

            with BytesIO(content) as bio:
                reader = PdfReader(bio)
                for idx, page in enumerate(reader.pages[:max_pages]):
                    raw_text = page.extract_text() or ""
                    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
                    pages_data.append({
                        "page_number": idx + 1,
                        "text": raw_text.strip(),
                        "lines": lines,
                        "ocr_applied": False,
                        "ocr_confidence": 0.99 if raw_text.strip() else 0.0,
                    })
            logger.info(f"Extracted native PDF text via pypdf from {len(pages_data)} pages of {filename}")
        except Exception as e:
            logger.warning(f"Native PDF extraction warning for {filename}: {e}")
        return pages_data

    @staticmethod
    def _parse_ocr_lines_and_confidence(ocr_res: Any) -> tuple[List[str], float]:
        lines: List[str] = []
        scores: List[float] = []
        if ocr_res:
            for item in ocr_res:
                if item and len(item) > 1 and item[1]:
                    lines.append(str(item[1]).strip())
                    if len(item) > 2 and item[2] is not None:
                        try:
                            scores.append(float(item[2]))
                        except (TypeError, ValueError):
                            pass
        mean_conf = round(sum(scores) / len(scores), 3) if scores else (0.85 if lines else 0.0)
        return lines, mean_conf

    @staticmethod
    def prepare_vision_jpeg(
        content: bytes,
        mime_type: str = "",
        max_dim: int = 1280,
        quality: int = 85,
        max_bytes: int = 350 * 1024,
    ) -> Optional[bytes]:
        """
        Compresses an image or scanned PDF page into a low-memory RGB JPEG (max 1280px, quality=85, < 350 KB)
        suitable for multimodal Gemini Vision calls on Render Free Tier (512 MB RAM).
        """
        if not content:
            return None
        pil_img = None
        pdf = None
        page = None
        bitmap = None
        try:
            if mime_type == "application/pdf" or content[:4] == b"%PDF":
                import pypdfium2 as pdfium

                pdf = pdfium.PdfDocument(content)
                if len(pdf) == 0:
                    return None
                page = pdf[0]
                page_w, page_h = page.get_size()
                scale = min(150.0 / 72.0, float(max_dim) / max(page_w, page_h, 1.0))
                scale = max(0.75, scale)
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil().convert("RGB")
            else:
                with BytesIO(content) as bio:
                    with Image.open(bio) as opened:
                        pil_img = opened.convert("RGB")

            if pil_img.width > max_dim or pil_img.height > max_dim:
                pil_img.thumbnail((max_dim, max_dim))

            for q in (quality, 72, 60, 48):
                out = BytesIO()
                pil_img.save(out, format="JPEG", quality=q, optimize=True)
                data = out.getvalue()
                if len(data) <= max_bytes or q == 48:
                    return data
            return None
        except Exception as exc:
            logger.warning(f"Could not prepare compressed vision JPEG: {exc}")
            return None
        finally:
            if pil_img is not None:
                try:
                    pil_img.close()
                except Exception:
                    pass
            if bitmap is not None:
                try:
                    bitmap.close()
                except Exception:
                    pass
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if pdf is not None:
                try:
                    pdf.close()
                except Exception:
                    pass
            gc.collect()

    @staticmethod
    def extract_text_with_pages(
        content: bytes,
        mime_type: str,
        filename: str = ""
    ) -> List[Dict[str, Any]]:
        """
        Tier 1 & 2 text extractor:
        - PDFs: embedded pypdfium2 text first; falls back to RapidOCR page rendering only if total text < 100 chars.
        - Images: adaptive grayscale RapidOCR (1280px for dense A4, 960px for narrow receipts) with confidence score.
        """
        pages_data: List[Dict[str, Any]] = []

        if mime_type == "application/pdf":
            pages_data = OCRService._extract_native_pdf_text(content, filename)

        total_native_chars = sum(len((p.get("text") or "").strip()) for p in pages_data) if pages_data else 0

        if mime_type == "application/pdf" and total_native_chars < 100:
            logger.info(f"Native PDF text < 100 chars ({total_native_chars}); running RapidOCR PDF extraction for {filename}")
            pdf_ocr_pages = OCRService._run_pdf_ocr(content, filename)
            if pdf_ocr_pages and any(p.get("text") for p in pdf_ocr_pages):
                pages_data = pdf_ocr_pages

        elif mime_type.startswith("image/"):
            logger.info(f"Applying adaptive memory-optimized image OCR extraction for {filename}")
            ocr_pages = OCRService._run_image_ocr(content, mime_type)
            if ocr_pages:
                pages_data = ocr_pages

        if not pages_data:
            pages_data = [{
                "page_number": 1,
                "text": "",
                "lines": [],
                "ocr_applied": True,
                "ocr_confidence": 0.0,
            }]

        return pages_data

    @staticmethod
    def _run_pdf_ocr(content: bytes, filename: str = "") -> List[Dict[str, Any]]:
        """
        Renders PDF pages at ~135 DPI (capped at OCR_PDF_MAX_DIM / 1280px) in grayscale via pypdfium2
        and extracts text via singleton RapidOCR, freeing buffers and running gc.collect() per page.
        """
        results: List[Dict[str, Any]] = []
        pdf = None
        try:
            import pypdfium2 as pdfium
            import numpy as np

            pdf = pdfium.PdfDocument(content)
            engine = OCRService._get_rapidocr_engine()
            num_pages = min(len(pdf), max(1, settings.MAX_PAGE_LIMIT))

            for idx in range(num_pages):
                page = None
                bitmap = None
                pil_img = None
                img_np = None
                try:
                    page = pdf[idx]
                    pdf_max_dim = max(960, min(1280, settings.OCR_PDF_MAX_DIM))
                    page_w, page_h = page.get_size()
                    scale = min(135.0 / 72.0, float(pdf_max_dim) / max(page_w, page_h, 1.0))
                    scale = max(0.5, scale)

                    bitmap = page.render(scale=scale)
                    pil_img = bitmap.to_pil().convert("L")
                    if pil_img.width > pdf_max_dim or pil_img.height > pdf_max_dim:
                        pil_img.thumbnail((pdf_max_dim, pdf_max_dim))

                    img_np = np.array(pil_img)
                    ocr_res, _ = OCRService._invoke_rapidocr(engine, img_np)
                    lines, mean_conf = OCRService._parse_ocr_lines_and_confidence(ocr_res)

                    results.append({
                        "page_number": idx + 1,
                        "text": "\n".join(lines),
                        "lines": lines,
                        "ocr_applied": True,
                        "ocr_confidence": mean_conf,
                    })
                except Exception as page_err:
                    logger.error(f"PDF page {idx + 1} OCR failed for {filename}: {page_err}")
                    results.append({
                        "page_number": idx + 1,
                        "text": "",
                        "lines": [],
                        "ocr_applied": True,
                        "ocr_confidence": 0.0,
                    })
                finally:
                    # Release page and pixel buffers immediately before next page
                    if img_np is not None:
                        del img_np
                    if pil_img is not None:
                        try:
                            pil_img.close()
                        except Exception:
                            pass
                        del pil_img
                    if bitmap is not None:
                        try:
                            bitmap.close()
                        except Exception:
                            pass
                        del bitmap
                    if page is not None:
                        try:
                            page.close()
                        except Exception:
                            pass
                        del page
                    gc.collect()

            total_lines = sum(len(r["lines"]) for r in results)
            logger.info(f"RapidOCR PDF extraction succeeded for {filename}: {total_lines} lines across {len(results)} pages.")
            return results
        except Exception as err:
            logger.error(f"RapidOCR PDF extraction failed for {filename}: {err}")
            raise OCRProcessingError(f"PDF OCR failed for '{filename}': {err}") from err
        finally:
            if pdf is not None:
                try:
                    pdf.close()
                except Exception:
                    pass
            gc.collect()

    @staticmethod
    def _run_image_ocr(content: bytes, mime_type: str) -> List[Dict[str, Any]]:
        """
        Adaptive grayscale RapidOCR: up to 1280px longest side for dense A4 invoices,
        960px for narrow thermal receipts, returning text + mean OCR confidence.
        """
        results: List[Dict[str, Any]] = []
        pil_img = None
        img_np = None

        try:
            import numpy as np

            engine = OCRService._get_rapidocr_engine()
            with BytesIO(content) as bio:
                with Image.open(bio) as opened:
                    orig_w, orig_h = opened.size
                    # Narrow tall receipts -> 960px; dense A4/wide bills -> 1280px
                    is_narrow_receipt = (orig_h / max(orig_w, 1) >= 1.8) or (orig_w < 800 and orig_h <= 1250)
                    img_max_dim = 960 if is_narrow_receipt else 1280
                    pil_img = opened.convert("L")
                    if pil_img.width > img_max_dim or pil_img.height > img_max_dim:
                        pil_img.thumbnail((img_max_dim, img_max_dim))
                    img_np = np.array(pil_img)

            ocr_res, _ = OCRService._invoke_rapidocr(engine, img_np)
            if ocr_res:
                lines, mean_conf = OCRService._parse_ocr_lines_and_confidence(ocr_res)
                results.append({
                    "page_number": 1,
                    "text": "\n".join(lines),
                    "lines": lines,
                    "ocr_applied": True,
                    "ocr_confidence": mean_conf,
                })
                logger.info(f"Successfully executed adaptive RapidOCR ({img_max_dim}px): {len(lines)} lines, conf={mean_conf}.")
                return results
        except Exception as r_err:
            logger.error(f"RapidOCR image extraction failed: {r_err}")
        finally:
            if img_np is not None:
                del img_np
            if pil_img is not None:
                try:
                    pil_img.close()
                except Exception:
                    pass
                del pil_img
            gc.collect()

        # Pytesseract fallback if available
        try:
            import pytesseract
            with BytesIO(content) as bio:
                with Image.open(bio) as img:
                    text = pytesseract.image_to_string(img.convert("L"))
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            results.append({
                "page_number": 1,
                "text": text.strip(),
                "lines": lines,
                "ocr_applied": True
            })
            logger.info("Successfully executed local Tesseract OCR.")
            return results
        except Exception as t_err:
            logger.info(f"Pytesseract not available or failed ({t_err}).")
        finally:
            gc.collect()

        results.append({
            "page_number": 1,
            "text": "",
            "lines": [],
            "ocr_applied": True
        })
        return results
