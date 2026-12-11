from typing import Any, Dict, List, Optional

from backend.app.services.financial_validation_service import FinancialValidationService


class DeterministicFinancialAnalyzer:
    """
    Deterministic Python financial calculation & ratio engine.
    Returns structured audit items containing:
    input_values, calculation, expected_result, actual_result, difference, validation_status.
    """

    def __init__(self, tolerance: float = 0.05):
        self.validator = FinancialValidationService(tolerance=tolerance)

    def analyze(self, document_type: str, extracted_data: Dict[str, Any]) -> Dict[str, Any]:
        validation = self.validator.validate(document_type, extracted_data)

        # Convert existing validation checks into standardized audit records
        calculations: List[Dict[str, Any]] = []
        for chk in validation.get("checks", []):
            calc_val = chk.get("calculated_value")
            rep_val = chk.get("reported_value")
            diff = chk.get("variance")
            calculations.append(
                {
                    "name": chk.get("name"),
                    "input_values": chk.get("operands", {}),
                    "calculation": chk.get("formula"),
                    "expected_result": calc_val,
                    "actual_result": rep_val,
                    "difference": diff,
                    "validation_status": chk.get("status"),
                    "description": chk.get("description"),
                }
            )

        ratios = self._compute_ratios(document_type, extracted_data)
        return {
            "validation": validation,
            "calculations": calculations,
            "ratios": ratios,
        }

    def _compute_ratios(self, document_type: str, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        doc_type = document_type.lower().strip().replace("-", "_").replace(" ", "_")
        get_num = FinancialValidationService._get_num
        get_p = FinancialValidationService._extract_period_val
        ratios: List[Dict[str, Any]] = []

        if doc_type == "invoice":
            sub = get_num(data.get("subtotal"))
            tax = get_num(data.get("tax_amount"))
            tot = get_num(data.get("total_amount"))
            if sub and sub > 0 and tax is not None:
                eff_tax_pct = round((tax / sub) * 100.0, 2)
                ratios.append(
                    {
                        "name": "effective_tax_rate_percent",
                        "input_values": {"tax_amount": tax, "subtotal": sub},
                        "calculation": "(tax_amount / subtotal) * 100",
                        "expected_result": eff_tax_pct,
                        "actual_result": eff_tax_pct,
                        "difference": 0.0,
                        "validation_status": "INFO",
                        "unit": "%",
                    }
                )
            if tot and tot > 0 and tax is not None:
                tax_share = round((tax / tot) * 100.0, 2)
                ratios.append(
                    {
                        "name": "tax_share_of_total_percent",
                        "input_values": {"tax_amount": tax, "total_amount": tot},
                        "calculation": "(tax_amount / total_amount) * 100",
                        "expected_result": tax_share,
                        "actual_result": tax_share,
                        "difference": 0.0,
                        "validation_status": "INFO",
                        "unit": "%",
                    }
                )

        elif doc_type == "balance_sheet":
            for p in data.get("periods") or []:
                assets = get_num(get_p(data.get("total_assets"), p))
                liab = get_num(get_p(data.get("total_liabilities"), p))
                eq = get_num(get_p(data.get("total_equity"), p))
                if liab is not None and eq and eq != 0:
                    dte = round(liab / eq, 4)
                    ratios.append(
                        {
                            "name": f"debt_to_equity_ratio_{p}",
                            "input_values": {"total_liabilities": liab, "total_equity": eq},
                            "calculation": "total_liabilities / total_equity",
                            "expected_result": dte,
                            "actual_result": dte,
                            "difference": 0.0,
                            "validation_status": "INFO",
                            "unit": "ratio",
                        }
                    )
                if eq is not None and assets and assets != 0:
                    eq_ratio = round((eq / assets) * 100.0, 2)
                    ratios.append(
                        {
                            "name": f"equity_to_assets_percent_{p}",
                            "input_values": {"total_equity": eq, "total_assets": assets},
                            "calculation": "(total_equity / total_assets) * 100",
                            "expected_result": eq_ratio,
                            "actual_result": eq_ratio,
                            "difference": 0.0,
                            "validation_status": "INFO",
                            "unit": "%",
                        }
                    )

        elif doc_type in ("profit_and_loss", "pnl", "income_statement"):
            for p in data.get("periods") or []:
                rev = get_num(get_p(data.get("total_income"), p)) or get_num(get_p(data.get("revenue"), p))
                exp = get_num(get_p(data.get("total_expenditure"), p))
                np_val = get_num(get_p(data.get("net_profit"), p))
                if rev and rev != 0 and np_val is not None:
                    margin = round((np_val / rev) * 100.0, 2)
                    ratios.append(
                        {
                            "name": f"net_profit_margin_percent_{p}",
                            "input_values": {"net_profit": np_val, "revenue": rev},
                            "calculation": "(net_profit / revenue) * 100",
                            "expected_result": margin,
                            "actual_result": margin,
                            "difference": 0.0,
                            "validation_status": "INFO",
                            "unit": "%",
                        }
                    )
                if rev and rev != 0 and exp is not None:
                    exp_ratio = round((exp / rev) * 100.0, 2)
                    ratios.append(
                        {
                            "name": f"expense_to_income_percent_{p}",
                            "input_values": {"total_expenditure": exp, "revenue": rev},
                            "calculation": "(total_expenditure / revenue) * 100",
                            "expected_result": exp_ratio,
                            "actual_result": exp_ratio,
                            "difference": 0.0,
                            "validation_status": "INFO",
                            "unit": "%",
                        }
                    )

        elif doc_type in ("cash_flow_statement", "cash_flow"):
            for p in data.get("periods") or []:
                op = get_num(get_p(data.get("operating_cash_flow"), p))
                inv = get_num(get_p(data.get("investing_cash_flow"), p))
                fin = get_num(get_p(data.get("financing_cash_flow"), p))
                if op is not None and inv is not None and fin is not None:
                    net_sum = round(op + inv + fin, 2)
                    ratios.append(
                        {
                            "name": f"net_cash_flow_sum_{p}",
                            "input_values": {"operating": op, "investing": inv, "financing": fin},
                            "calculation": "operating_cash_flow + investing_cash_flow + financing_cash_flow",
                            "expected_result": net_sum,
                            "actual_result": net_sum,
                            "difference": 0.0,
                            "validation_status": "INFO",
                            "unit": "currency",
                        }
                    )

        return ratios
