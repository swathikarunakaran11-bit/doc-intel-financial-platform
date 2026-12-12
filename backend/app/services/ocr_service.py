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
    def extract_text_with_pages(
        content: bytes,
        mime_type: str,
        filename: str = ""
    ) -> List[Dict[str, Any]]:
        """
        Extracts text from PDF or images, segmenting by page number.
        Returns a list of dicts: [{'page_number': 1, 'text': '...', 'lines': [...]}]
        """
        pages_data: List[Dict[str, Any]] = []

        if mime_type == "application/pdf":
            try:
                from pypdf import PdfReader

                with BytesIO(content) as bio:
                    reader = PdfReader(bio)
                    for idx, page in enumerate(reader.pages):
                        page_num = idx + 1
                        raw_text = page.extract_text() or ""
                        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
                        pages_data.append({
                            "page_number": page_num,
                            "text": raw_text.strip(),
                            "lines": lines,
                            "ocr_applied": False
                        })
                logger.info(f"Extracted native text from {len(pages_data)} PDF pages of {filename}")
            except Exception as e:
                logger.warning(f"Native PDF extraction warning for {filename}: {e}")

        has_sufficient_text = any(len(p.get("text", "").strip()) > 40 for p in pages_data) if pages_data else False

        if mime_type == "application/pdf" and not has_sufficient_text:
            logger.info(f"Applying memory-optimized PDF page rendering and OCR extraction for {filename}")
            pdf_ocr_pages = OCRService._run_pdf_ocr(content, filename)
            if pdf_ocr_pages and any(p.get("text") for p in pdf_ocr_pages):
                pages_data = pdf_ocr_pages

        elif mime_type.startswith("image/"):
            logger.info(f"Applying memory-optimized image OCR extraction for {filename}")
            ocr_pages = OCRService._run_image_ocr(content, mime_type)
            if ocr_pages:
                pages_data = ocr_pages

        if not pages_data:
            pages_data = [{
                "page_number": 1,
                "text": "",
                "lines": [],
                "ocr_applied": True
            }]

        return pages_data

    @staticmethod
    def _run_pdf_ocr(content: bytes, filename: str = "") -> List[Dict[str, Any]]:
        """
        Renders PDF pages at ~120-140 DPI (capped at 1200px) in grayscale via pypdfium2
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
                    pdf_max_dim = max(640, settings.OCR_PDF_MAX_DIM)
                    page_w, page_h = page.get_size()
                    # Target ~135 DPI while clamping max dimension for fast low-RAM Render OCR
                    scale = min(135.0 / 72.0, float(pdf_max_dim) / max(page_w, page_h, 1.0))
                    scale = max(0.5, scale)

                    bitmap = page.render(scale=scale)
                    pil_img = bitmap.to_pil().convert("L")
                    if pil_img.width > pdf_max_dim or pil_img.height > pdf_max_dim:
                        pil_img.thumbnail((pdf_max_dim, pdf_max_dim))

                    img_np = np.array(pil_img)
                    ocr_res, _ = OCRService._invoke_rapidocr(engine, img_np)

                    lines: List[str] = []
                    if ocr_res:
                        lines = [str(item[1]).strip() for item in ocr_res if item and len(item) > 1 and item[1]]

                    results.append({
                        "page_number": idx + 1,
                        "text": "\n".join(lines),
                        "lines": lines,
                        "ocr_applied": True
                    })
                except Exception as page_err:
                    logger.error(f"PDF page {idx + 1} OCR failed for {filename}: {page_err}")
                    results.append({
                        "page_number": idx + 1,
                        "text": "",
                        "lines": [],
                        "ocr_applied": True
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
        Runs grayscale memory-bounded RapidOCR (ONNX Runtime) with explicit cleanup and gc.collect().
        """
        results: List[Dict[str, Any]] = []
        pil_img = None
        img_np = None

        try:
            import numpy as np

            img_max_dim = max(640, settings.OCR_IMAGE_MAX_DIM)
            engine = OCRService._get_rapidocr_engine()
            with BytesIO(content) as bio:
                with Image.open(bio) as opened:
                    pil_img = opened.convert("L")
                    if pil_img.width > img_max_dim or pil_img.height > img_max_dim:
                        pil_img.thumbnail((img_max_dim, img_max_dim))
                    img_np = np.array(pil_img)

            ocr_res, _ = OCRService._invoke_rapidocr(engine, img_np)
            if ocr_res:
                lines = [str(item[1]).strip() for item in ocr_res if item and len(item) > 1 and item[1]]
                results.append({
                    "page_number": 1,
                    "text": "\n".join(lines),
                    "lines": lines,
                    "ocr_applied": True
                })
                logger.info(f"Successfully executed RapidOCR: extracted {len(lines)} lines.")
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
