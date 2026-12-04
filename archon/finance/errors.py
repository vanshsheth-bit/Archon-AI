class FinanceError(Exception):
    """A business-rule violation the caller (user, UI or agent) can act on."""

    status_code = 400


class NotFound(FinanceError):
    status_code = 404


class UnknownHSNError(FinanceError):
    """No confirmed GST rate exists for an HSN/SAC code. Ask the owner; never guess."""

    status_code = 422

    def __init__(self, hsn_code: str):
        self.hsn_code = hsn_code
        super().__init__(
            f"No GST rate on record for HSN/SAC {hsn_code}. "
            "Ask the business owner for the rate and save it before invoicing."
        )


class ApprovalError(FinanceError):
    status_code = 403
