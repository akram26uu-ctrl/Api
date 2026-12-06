from enum import Enum


class MerchantStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    SUSPENDED = "suspended"


class OrderStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    RETURNED = "returned"


class RiskDecision(str, Enum):
    ALLOW = "allow"
    REVIEW = "review"
    REJECT = "reject"


class RiskEventType(str, Enum):
    VPN_DETECTED = "vpn_detected"
    PROXY_DETECTED = "proxy_detected"

    HIGH_CANCEL_RATE = "high_cancel_rate"

    PHONE_REUSED = "phone_reused"
    DEVICE_REUSED = "device_reused"
    ADDRESS_REUSED = "address_reused"

    NEW_DEVICE = "new_device"

    REPEATED_REQUEST = "repeated_request"

    MULTIPLE_CUSTOMERS_SAME_PHONE = (
        "multiple_customers_same_phone"
    )

    MULTIPLE_PHONES_SAME_DEVICE = (
        "multiple_phones_same_device"
    )

    MULTIPLE_CUSTOMERS_SAME_IP = (
        "multiple_customers_same_ip"
    )

    HIGH_IP_FREQUENCY = "high_ip_frequency"

    HIGH_ORDER_FREQUENCY = "high_order_frequency"

    DUPLICATE_ORDER_PATTERN = "duplicate_order_pattern"
    BURST_NETWORK_ACTIVITY = "burst_network_activity"
    STRONG_IDENTITY_COMBINATION = "strong_identity_combination"
    HIGH_CUSTOMER_VELOCITY = "high_customer_velocity"
    HIGH_PHONE_VELOCITY = "high_phone_velocity"
    HIGH_DEVICE_VELOCITY = "high_device_velocity"
    MULTIPLE_CUSTOMERS_SAME_ADDRESS = "multiple_customers_same_address"
    MULTIPLE_CUSTOMERS_SAME_DEVICE = "multiple_customers_same_device"
    HIGH_IP_REPUTATION = "high_ip_reputation"
    BOT_ACTIVITY = "bot_activity"
    TOR_DETECTED = "tor_detected"
    GLOBAL_PHONE_REPUTATION = "global_phone_reputation"
    GLOBAL_DEVICE_REPUTATION = "global_device_reputation"
    GLOBAL_IP_REPUTATION = "global_ip_reputation"
    IDENTITY_CLUSTER_RISK = "identity_cluster_risk"
    UNUSUAL_ORDER_QUANTITY = "unusual_order_quantity"
    UNUSUAL_ORDER_VALUE = "unusual_order_value"
    TRUSTED_CUSTOMER_HISTORY = "trusted_customer_history"
    LOW_QUALITY_IDENTITY = "low_quality_identity"
    SUSPICIOUS_PHONE_NUMBER = "suspicious_phone_number"
    ADDRESS_LOCATION_MISMATCH = "address_location_mismatch"
    PHONE_BLOCKLISTED = "phone_blocklisted"
    PHONE_TRUSTLISTED = "phone_trustlisted"
    REMOTE_DELIVERY_ZONE = "remote_delivery_zone"
    UNANSWERED_CONFIRMATIONS = "unanswered_confirmations"
    GLOBAL_PHONE_TRUST = "global_phone_trust"
    ADDRESS_UNVERIFIED = "address_unverified"
    AI_REVIEW = "ai_review"


class ConfirmationOutcome(str, Enum):
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    NO_ANSWER = "no_answer"
    CALLBACK = "callback"
    WRONG_NUMBER = "wrong_number"
    DUPLICATE = "duplicate"
    POSTPONED = "postponed"
    NEEDS_REVIEW = "needs_review"


class CancelReason(str, Enum):
    CHANGED_MIND = "changed_mind"
    PRICE_TOO_HIGH = "price_too_high"
    DELIVERY_FEE = "delivery_fee"
    DELIVERY_TOO_SLOW = "delivery_too_slow"
    ORDERED_ELSEWHERE = "ordered_elsewhere"
    NEVER_ORDERED = "never_ordered"
    OUT_OF_COVERAGE = "out_of_coverage"
    OTHER = "other"
    # Automatic cancellation once call attempts are exhausted (on_max = cancel).
    UNREACHABLE = "unreachable"


class QueueState(str, Enum):
    OPEN = "open"
    SCHEDULED = "scheduled"
    UNREACHABLE = "unreachable"
    CLOSED = "closed"
