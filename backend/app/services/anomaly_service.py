from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.app.models.document import DocumentRecord
from backend.app.services.financial_validation_service import FinancialValidationService


class AnomalyDetectionService:
    """
    Lightweight CPU-friendly Isolation Forest anomaly detector for financial documents.
    Statistical outlier detection is NOT proof of fraud; no accuracy is claimed without labelled data.
    """

    MIN_SAMPLES = 5
    DISCLAIMER = (
        "Statistical anomaly detection via Isolation Forest highlights numerical or structural "
        "outliers relative to the uploaded corpus. It is NOT proof of fraud, and no accuracy "
        "metric is claimed because no labelled fraud dataset is provided."
    )

    def analyze_corpus(
        self,
        db: Session,
        owner_id: str = "default",
        target_document_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        import numpy as np
        from sklearn.ensemble import IsolationForest
        from sklearn.preprocessing import StandardScaler

        docs = (
            db.query(DocumentRecord)
            .filter(DocumentRecord.owner_id == owner_id)
            .order_by(DocumentRecord.created_at.desc())
            .all()
        )
        if not docs:
            return {
                "status": "insufficient_data",
                "algorithm": "IsolationForest (scikit-learn)",
                "sample_count": 0,
                "min_required_samples": self.MIN_SAMPLES,
                "message": "No authorized documents available for anomaly detection.",
                "disclaimer": self.DISCLAIMER,
                "results": [],
                "target_result": None,
            }

        entity_counts = self._count_entities(docs)
        feature_rows: List[List[float]] = []
        valid_docs: List[DocumentRecord] = []

        for d in docs:
            feats = self._extract_features(d, entity_counts)
            if feats is not None and all(np.isfinite(feats)):
                feature_rows.append(feats)
                valid_docs.append(d)

        if len(valid_docs) < self.MIN_SAMPLES:
            return {
                "status": "insufficient_data",
                "algorithm": "IsolationForest (scikit-learn)",
                "sample_count": len(valid_docs),
                "min_required_samples": self.MIN_SAMPLES,
                "message": (
                    f"Insufficient data for Isolation Forest: found {len(valid_docs)} valid documents, "
                    f"need at least {self.MIN_SAMPLES}."
                ),
                "disclaimer": self.DISCLAIMER,
                "results": [],
                "target_result": None,
            }

        X = np.array(feature_rows, dtype=float)
        scaler = StandardScaler()
        X_scaled = scaler.fit_transform(X)

        model = IsolationForest(
            n_estimators=100,
            contamination="auto",
            random_state=42,
        )
        preds = model.fit_predict(X_scaled)  # -1 = outlier, 1 = normal
        raw_scores = model.decision_function(X_scaled)  # lower = more anomalous

        feature_names = [
            "primary_amount",
            "secondary_amount",
            "expense_or_tax_ratio",
            "entity_frequency",
            "validation_fail_count",
            "confidence_gap",
        ]

        # Compute z-scores safely for explainability
        means = np.mean(X, axis=0)
        stds = np.where(np.std(X, axis=0) > 1e-6, np.std(X, axis=0), 1.0)

        results: List[Dict[str, Any]] = []
        now_iso = datetime.now(timezone.utc).isoformat()

        for idx, doc in enumerate(valid_docs):
            raw_score = float(raw_scores[idx])
            is_outlier = bool(preds[idx] == -1)
            # Map decision_function (~[-0.5, 0.5]) to intuitive [0, 1] risk index
            risk_index = round(float(max(0.0, min(1.0, 0.5 - raw_score))), 4)
            risk_level = "outlier" if is_outlier else ("elevated" if risk_index >= 0.52 else "normal")

            z_devs = []
            for f_idx, fname in enumerate(feature_names):
                z_val = float((X[idx, f_idx] - means[f_idx]) / stds[f_idx])
                if abs(z_val) >= 1.2:
                    z_devs.append(
                        {
                            "feature": fname,
                            "value": round(float(X[idx, f_idx]), 4),
                            "z_score": round(z_val, 2),
                        }
                    )
            z_devs.sort(key=lambda item: abs(item["z_score"]), reverse=True)

            doc_res = {
                "document_id": doc.id,
                "document_name": doc.document_name,
                "document_type": doc.document_type,
                "status": "analyzed",
                "is_anomaly": is_outlier,
                "risk_level": risk_level,
                "decision_score": round(raw_score, 4),
                "anomaly_score": risk_index,
                "features": {fname: round(float(X[idx, f_i]), 4) for f_i, fname in enumerate(feature_names)},
                "top_deviations": z_devs[:3],
                "disclaimer": self.DISCLAIMER,
                "analyzed_at": now_iso,
            }
            doc.anomaly_results = doc_res
            results.append(doc_res)

        db.commit()

        target_res = None
        if target_document_id:
            target_res = next((r for r in results if r["document_id"] == target_document_id), None)

        return {
            "status": "analyzed",
            "algorithm": "IsolationForest (scikit-learn)",
            "sample_count": len(valid_docs),
            "anomaly_count": sum(1 for r in results if r["is_anomaly"]),
            "disclaimer": self.DISCLAIMER,
            "results": results,
            "target_result": target_res,
        }

    @staticmethod
    def _extract_entity_label(doc: DocumentRecord) -> str:
        data = doc.extracted_data or {}
        for key in ("vendor_name", "entity_name", "customer_name"):
            val = data.get(key)
            if isinstance(val, dict) and val.get("value"):
                return str(val["value"]).strip().lower()
        return "unknown"

    @classmethod
    def _count_entities(cls, docs: List[DocumentRecord]) -> Counter:
        return Counter(cls._extract_entity_label(d) for d in docs)

    @classmethod
    def _extract_features(cls, doc: DocumentRecord, entity_counts: Counter) -> Optional[List[float]]:
        data = doc.extracted_data or {}
        if not isinstance(data, dict) or not data:
            return None

        get_num = FinancialValidationService._get_num
        get_p = FinancialValidationService._extract_period_val

        primary_amt = 0.0
        secondary_amt = 0.0

        if doc.document_type == "invoice":
            primary_amt = float(get_num(data.get("total_amount")) or get_num(data.get("subtotal")) or 0.0)
            secondary_amt = float(get_num(data.get("tax_amount")) or 0.0)
        else:
            periods = data.get("periods") or []
            p0 = periods[0] if periods else None
            if doc.document_type == "balance_sheet" and p0:
                primary_amt = float(get_num(get_p(data.get("total_assets"), p0)) or 0.0)
                secondary_amt = float(get_num(get_p(data.get("total_liabilities"), p0)) or 0.0)
            elif doc.document_type in ("profit_and_loss", "pnl", "income_statement") and p0:
                primary_amt = float(
                    get_num(get_p(data.get("total_income"), p0))
                    or get_num(get_p(data.get("revenue"), p0))
                    or 0.0
                )
                secondary_amt = float(get_num(get_p(data.get("total_expenditure"), p0)) or 0.0)
            elif doc.document_type in ("cash_flow_statement", "cash_flow") and p0:
                primary_amt = float(abs(get_num(get_p(data.get("operating_cash_flow"), p0)) or 0.0))
                secondary_amt = float(abs(get_num(get_p(data.get("investing_cash_flow"), p0)) or 0.0))

        ratio = (secondary_amt / primary_amt) if primary_amt > 0 else 0.0
        entity_freq = float(entity_counts.get(cls._extract_entity_label(doc), 1))

        checks = (doc.validation_results or {}).get("checks") or []
        fail_count = float(sum(1 for c in checks if c.get("status") == "FAIL"))
        conf = float(doc.overall_confidence if doc.overall_confidence is not None else 0.9)
        conf_gap = max(0.0, round(1.0 - conf, 4))

        return [
            float(primary_amt),
            float(secondary_amt),
            float(ratio),
            entity_freq,
            fail_count,
            conf_gap,
        ]
