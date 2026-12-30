"""Dividend/AgE refund estimates and the chronological taxed-lot state.

The state is shared by the loss-pot ledger and the tax-correction attribution
so both use the same view of refundable tax. Each positive income event stores a
token with the remaining gross of its taxed excess, the refundable tax on that
excess, and the refundable tax on the share that was covered by the loss pot at
event time.
"""

from .constants import AGE_EVENT_TYPE, KEST_RATE


def _has_excess_foreign_withholding(tr, gross, tax):
    """Return True if a non-AT dividend clearly includes foreign tax above 27.5 % total.

    A 1.5-cent buffer above 27.5 % avoids false positives from cent rounding on
    tiny dividends (e.g. DE 26.375 % + 12.5 % AT KESt or NO 25 % + 12.5 % AT KESt
    exceed 27.5 % clearly).
    """
    isin = str(tr.get("isin") or "")
    return not isin.startswith("AT") and gross > 0 and tax - gross * KEST_RATE > 0.015


def _age_gross_income(tr):
    """Gross AgE income estimated from withheld tax (tax / 27.5 %).

    Note: TR timeline exports and AgE PDFs only contain the withheld tax, not
    the OeKB taxable base or creditable foreign withholding tax. This is an
    approximation when foreign withholding tax reduced the AT KESt on the AgE.
    """
    return float(tr.get("tax") or 0.0) / KEST_RATE


def _dividend_tax_base(tr):
    """Return (gross income, Austrian KESt rate) for a dividend record."""
    tax = float(tr.get("tax") or 0.0)
    if tr.get("event_type") == AGE_EVENT_TYPE:
        return _age_gross_income(tr), KEST_RATE
    net_raw = tr.get("net")
    net = float(net_raw if net_raw is not None else (tr.get("total") or 0.0))
    gross = net + tax
    if str(tr.get("isin") or "").startswith("US"):
        if gross <= 0 or tax / gross < 0.20:
            return 0.0, 0.0
        return gross, 0.125
    if _has_excess_foreign_withholding(tr, gross, tax):
        return gross, 0.125
    return gross, KEST_RATE


def estimate_dividend_tax_refund(tr, available_loss_pot=None):
    """Estimate the refundable Austrian KESt part of a taxed dividend/distribution.

    US dividends normally combine 15 % US withholding and 12.5 % Austrian KESt
    (27.5 % total). Only the Austrian part is typically refunded by a
    Steuerkorrektur. For ETF distributions without foreign withholding the full
    withheld tax is estimated. Other countries fall back to the full withheld
    tax, which is only an approximation if foreign withholding applies.
    If `available_loss_pot` is given, the refund is capped by the part of the
    dividend that can be offset by that loss pot.
    """
    tax = float(tr.get("tax") or 0.0)
    if tax <= 1e-9:
        return 0.0
    gross, austrian_rate = _dividend_tax_base(tr)
    if gross <= 0 or austrian_rate <= 0:
        return 0.0
    if tr.get("event_type") == AGE_EVENT_TYPE:
        full_refund = round(tax, 2)
    elif austrian_rate < KEST_RATE:
        full_refund = round(gross * austrian_rate, 2)
    else:
        full_refund = round(min(tax, gross * austrian_rate), 2)
    if available_loss_pot is None:
        return full_refund
    offset = max(0.0, min(gross, available_loss_pot))
    return min(full_refund, round(offset * austrian_rate, 2))


def _ledger_dividend_income(tr):
    """Return (gross income, tax rate) for loss-pot consumption.

    Unlike the refund estimate, every positive dividend/AgE gross consumes the
    loss pot, even if a US dividend has only 15 % foreign withholding and no
    refundable Austrian KESt estimate.
    """
    tax = float(tr.get("tax") or 0.0)
    if tr.get("event_type") == AGE_EVENT_TYPE:
        return _age_gross_income(tr), KEST_RATE
    net_raw = tr.get("net")
    net = float(net_raw if net_raw is not None else (tr.get("total") or 0.0))
    gross = net + tax
    if gross <= 1e-9:
        return 0.0, 0.0
    rate = (
        0.125
        if str(tr.get("isin") or "").startswith("US")
        or _has_excess_foreign_withholding(tr, gross, tax)
        else KEST_RATE
    )
    return gross, rate


class TaxState:
    """Chronological loss pot with taxed lots and refundable-tax tokens.

    `loss_pot` collects losses; positive income consumes it first. The excess is
    tracked in `positive_balance` and as a token per income trade:

    - `offset`: remaining refundable tax on the income share that was covered by
      the loss pot at event time. Refunding it changes neither pot nor positive
      balance.
    - `tax`: remaining refundable tax on the taxed excess.
    - `remaining`: remaining gross of the taxed excess in `positive_balance`.
    - `rate`: Austrian KESt rate used to convert `tax` into gross.
    - `total`: open refundable tax (`offset + tax`), used for matching.
    - `trade`: source trade.
    """

    def __init__(self):
        self.loss_pot = 0.0
        self.positive_balance = 0.0
        self.tokens = {}

    @staticmethod
    def _normalize(token):
        for key in ("offset", "tax", "remaining"):
            if abs(token[key]) < 1e-9:
                token[key] = 0.0
        token["total"] = token["offset"] + token["tax"]
        if token["total"] < 1e-9:
            token["total"] = 0.0

    def add_loss(self, amount):
        """Add a realized loss to the pot."""
        self.loss_pot += max(0.0, float(amount))

    def add_refund_token(self, trade, refundable_tax):
        """Track refundable tax on an event without a taxed excess."""
        refundable_tax = max(0.0, float(refundable_tax))
        if refundable_tax <= 1e-9:
            return None
        token = {
            "trade": trade,
            "offset": refundable_tax,
            "tax": 0.0,
            "remaining": 0.0,
            "rate": KEST_RATE,
            "total": refundable_tax,
        }
        self.tokens[id(trade)] = token
        return token

    def add_income(self, trade, gross, refundable_tax, rate, *, is_sale):
        """Add positive income; return the gross share covered by the loss pot."""
        if gross <= 1e-9:
            return 0.0
        offset = min(self.loss_pot, gross)
        self.loss_pot = max(0.0, self.loss_pot - offset)
        excess = max(0.0, gross - offset)
        self.positive_balance += excess
        refundable_tax = max(0.0, float(refundable_tax))
        rate = rate if rate > 1e-9 else KEST_RATE
        if is_sale:
            lot_tax = min(refundable_tax, excess * rate) if excess > 1e-9 and rate > 1e-9 else 0.0
            offset_tax = max(0.0, refundable_tax - lot_tax)
        else:
            offset_tax = refundable_tax * offset / gross
            lot_tax = max(0.0, refundable_tax - offset_tax)
        token = {
            "trade": trade,
            "offset": offset_tax,
            "tax": lot_tax,
            "remaining": excess,
            "rate": rate,
            "total": offset_tax + lot_tax,
        }
        self._normalize(token)
        self.tokens[id(trade)] = token
        return offset

    def _consume_lot_tax(self, token, lot_used):
        """Reduce lot tax by `lot_used`; return the consumed gross."""
        if lot_used <= 1e-12 or token["rate"] <= 1e-9 or token["remaining"] <= 1e-9:
            return 0.0
        gross = min(lot_used / token["rate"], token["remaining"])
        actual_tax = min(lot_used, gross * token["rate"])
        token["tax"] = max(0.0, token["tax"] - actual_tax)
        token["remaining"] = max(0.0, token["remaining"] - gross)
        if token["remaining"] <= 1e-9:
            # A rounded lot tax can leave a sub-cent residual that is not backed
            # by any remaining gross; clear it together with the lot.
            token["remaining"] = 0.0
            token["tax"] = 0.0
        return gross

    def consume_sources(self, source_items, year=None):
        """Consume the tax shares of explicit attribution `sources`.

        With `year`, only sources from that booking year are consumed (main-year
        ledger behavior). Returns ``None`` when no matching open share exists.
        """
        entries = []
        for item in source_items or []:
            source = item.get("trade")
            if source is None:
                continue
            source_timestamp = source.get("timestamp")
            if year is not None and (source_timestamp is None or source_timestamp.year != year):
                continue
            token = self.tokens.get(id(source))
            if token is None or token["total"] <= 1e-9:
                continue
            share = min(max(0.0, float(item.get("tax") or 0.0)), token["total"])
            if share > 1e-9:
                entries.append((token, share))
        if not entries:
            return None
        return self.consume(entries)

    def consume(self, entries):
        """Consume refundable tax from tokens in `entries` = ``[(token, share)]``.

        Each share pays down the pot-covered tax (`offset`) first, then the
        refundable tax of the taxed lot. Lot tax reduces the lot gross by
        `tax / rate`, `positive_balance` by that gross, and the loss pot by up
        to the same gross (whichever is smaller). Returns the consumed amounts.
        """
        consumed_offset = 0.0
        consumed_lot_tax = 0.0
        gross_total = 0.0
        for token, raw_share in entries:
            share = max(0.0, float(raw_share))
            total = token["total"]
            if share <= 1e-12 or total <= 1e-12:
                continue
            if share >= total - 1e-6:
                offset_used = token["offset"]
                lot_used = token["tax"]
                rate = token["rate"]
                gross = 0.0
                if lot_used > 1e-12 and rate > 1e-9:
                    gross = min(lot_used / rate, token["remaining"])
                    if token["remaining"] * rate - lot_used <= 0.00501:
                        # Half-cent rounding of the lot tax covers the whole excess.
                        gross = token["remaining"]
                token["offset"] = 0.0
                token["tax"] = 0.0
                token["remaining"] = max(0.0, token["remaining"] - gross)
                token["total"] = 0.0
                consumed_offset += offset_used
                consumed_lot_tax += lot_used
                gross_total += gross
                continue
            offset_used = min(share, token["offset"])
            token["offset"] = max(0.0, token["offset"] - offset_used)
            rest = share - offset_used
            lot_used = min(rest, token["tax"])
            gross = self._consume_lot_tax(token, lot_used)
            token["total"] = token["offset"] + token["tax"]
            self._normalize(token)
            consumed_offset += offset_used
            consumed_lot_tax += min(lot_used, gross * token["rate"]) if gross else 0.0
            gross_total += gross
        self.positive_balance = max(0.0, self.positive_balance - gross_total)
        pot_consumed = min(self.loss_pot, gross_total)
        self.loss_pot = max(0.0, self.loss_pot - pot_consumed)
        return {
            "tax": consumed_offset + consumed_lot_tax,
            "offset": consumed_offset,
            "lot_tax": consumed_lot_tax,
            "gross": gross_total,
            "pot_consumed": pot_consumed,
        }

    def consume_aggregate(self, amount):
        """Consume `amount` from all open tokens without a specific source.

        Used when no unique source matches: pot-covered tax (`offset`) is used
        first, then lot tax proportionally across the open tokens using each
        token's own rate. Returns the consumed amounts; amounts beyond the open
        refundable tax (plus 5 ct tolerance) have no effect.
        """
        amount = max(0.0, float(amount))
        open_tokens = [token for token in self.tokens.values() if token["total"] > 1e-9]
        total_open = sum(token["total"] for token in open_tokens)
        if amount <= 1e-9 or total_open <= 1e-9 or amount > total_open + 0.05:
            return {"tax": 0.0, "offset": 0.0, "lot_tax": 0.0, "gross": 0.0, "pot_consumed": 0.0}
        amount = min(amount, total_open)
        offset_total = sum(token["offset"] for token in open_tokens)
        offset_used = min(amount, offset_total)
        if offset_used > 1e-12 and offset_total > 1e-12:
            for token in open_tokens:
                if token["offset"] > 0.0:
                    token["offset"] = max(
                        0.0, token["offset"] - offset_used * token["offset"] / offset_total
                    )
        remaining = max(0.0, amount - offset_used)
        lot_entries = []
        for token in open_tokens:
            rate = token["rate"]
            if token["tax"] > 1e-12 and token["remaining"] > 1e-9 and rate > 1e-9:
                effective_tax = min(token["tax"], token["remaining"] * rate)
                if effective_tax > 1e-12:
                    lot_entries.append((token, effective_tax))
        total_lot_tax = sum(effective_tax for _, effective_tax in lot_entries)
        lot_used_total = 0.0
        gross_total = 0.0
        if remaining > 1e-12 and total_lot_tax > 1e-12:
            remaining = min(remaining, total_lot_tax)
            for token, effective_tax in lot_entries:
                lot_used = min(token["tax"], remaining * effective_tax / total_lot_tax)
                gross = self._consume_lot_tax(token, lot_used)
                if gross > 0.0 and token["rate"] > 1e-9:
                    lot_used_total += min(lot_used, gross * token["rate"])
                gross_total += gross
        for token in open_tokens:
            self._normalize(token)
        self.positive_balance = max(0.0, self.positive_balance - gross_total)
        pot_consumed = min(self.loss_pot, gross_total)
        self.loss_pot = max(0.0, self.loss_pot - pot_consumed)
        return {
            "tax": offset_used + lot_used_total,
            "offset": offset_used,
            "lot_tax": lot_used_total,
            "gross": gross_total,
            "pot_consumed": pot_consumed,
        }
