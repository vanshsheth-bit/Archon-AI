class MarketingError(Exception):
    """A marketing rule or constraint violation the caller (user, UI or agent) can act on."""

    status_code = 400


class NotFound(MarketingError):
    status_code = 404


class BrandProfileMissingError(MarketingError):
    """No confirmed brand profile on record; ask the owner for brand voice/audience first."""

    status_code = 422


class ChannelConstraintError(MarketingError):
    """Content violates channel formatting, character, hashtag, or artifact-type rules."""

    status_code = 422


class ApprovalError(MarketingError):
    status_code = 403
