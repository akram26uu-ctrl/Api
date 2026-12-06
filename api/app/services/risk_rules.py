from dataclasses import dataclass
from datetime import timedelta

from app.core.algeria_geo import location_mismatch, remote_wilaya, verify_location, wilaya_name
from app.core.order_quality import identity_quality_issues, phone_issues
from app.core.risk_config import GLOBAL_IP_WINDOW_DAYS, SHARED_IP_WINDOW_DAYS, is_mobile_network
from app.models.enums import RiskEventType
from app.models.order import Order
from app.models.risk_event import RiskEvent
from app.models.risk_profile import RiskProfile
from app.repositories.order_repository import OrderRepository
from app.services.network_intelligence import NetworkIntelResult


@dataclass
class RiskRuleResult:
    score: int
    event: RiskEvent | None = None


class RiskRules:
    def __init__(
        self,
        order_repository: OrderRepository,
        profile: RiskProfile,
        look_ahead: bool = False,
    ):
        self.order_repository = order_repository
        self.profile = profile
        # Set when an *earlier* order is scored again because later orders
        # arrived: time windows then also look at what followed it.
        self.look_ahead = look_ahead
        self._global_counts: dict = {}

    # Merchant-wide frequency is only suspicious relative to the merchant's own
    # normal traffic at the same time of day over the previous 7 days.
    TRAFFIC_BASELINE_DAYS = 7
    TRAFFIC_SPIKE_MULTIPLIER = 3.0
    # Without comparable history (new merchant, quiet night hours) a flood is
    # most anomalous, not least: fire on a large absolute burst instead.
    COLD_START_BURST_MULTIPLIER = 3


    # A phone that already paid for several delivered COD orders at this
    # merchant is a proven buyer: its repeat usage is loyalty, not risk.
    TRUSTED_MIN_DELIVERED = 3
    TRUSTED_MAX_BAD_RATE = 0.20
    TRUSTED_HISTORY_SCORE = -10

    def evaluate_trusted_history(self, order: Order) -> RiskRuleResult:
        if order.phone_identifier_id is None or order.customer_id is None:
            return RiskRuleResult(score=0)
        delivered, bad = self.order_repository.buyer_outcome_history(
            merchant_id=order.merchant_id,
            environment=order.environment,
            customer_id=order.customer_id,
            phone_identifier_id=order.phone_identifier_id,
            exclude_order_id=order.id,
        )
        if delivered < self.TRUSTED_MIN_DELIVERED:
            return RiskRuleResult(score=0)
        bad_rate = bad / (delivered + bad)
        if bad_rate > self.TRUSTED_MAX_BAD_RATE:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.TRUSTED_HISTORY_SCORE,
            event=RiskEvent(
                event_type=RiskEventType.TRUSTED_CUSTOMER_HISTORY,
                score_impact=self.TRUSTED_HISTORY_SCORE,
                event_data={
                    "delivered_orders": delivered,
                    "bad_orders": bad,
                    "bad_rate": round(bad_rate, 3),
                    "minimum_delivered": self.TRUSTED_MIN_DELIVERED,
                },
            ),
        )

    def _windowed(self, count, order: Order, window: timedelta, **filters) -> int:
        """``count`` over the window that ends at the order.

        With ``look_ahead`` the window that *starts* at the order is counted
        too and the larger wins: the first order of a burst is as much part of
        it as the last. The two are never added together, so the rule keeps
        its meaning ("N orders within W") instead of silently becoming 2W.
        """
        at = order.created_at
        before = count(since=at - window, until=at if self.look_ahead else None, **filters)
        if not self.look_ahead:
            return before
        return max(before, count(since=at, until=at + window, **filters))

    @staticmethod
    def _self_count(identifier) -> int:
        """Distinct-entity counts are "other entities + the current one", so
        the result no longer depends on whether this customer has history."""
        return 1 if identifier is not None else 0

    def evaluate_high_cancel_rate(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.customer_id is None and order.phone_identifier_id is None:
            return RiskRuleResult(score=0)

        def history(customer_id, phone_identifier_id):
            previous, finalized, bad = self.order_repository.customer_outcome_counts(
                merchant_id=order.merchant_id,
                environment=order.environment,
                customer_id=customer_id,
                phone_identifier_id=phone_identifier_id,
                exclude_order_id=order.id,
            )
            fires = (
                finalized >= self.profile.high_cancel_rate_min_orders
                and bad / finalized >= self.profile.high_cancel_rate_threshold
            )
            return fires, previous, finalized, bad

        # The customer's own record first. If it is clean, look at everything
        # placed on the same phone: typing a new name on a number that keeps
        # refusing deliveries must not reset the rate. That weaker, phone-only
        # evidence is labelled so trust and combined signals can tell it apart.
        history_scope = "customer"
        fires, previous_orders, total_orders, cancelled_orders = (
            history(order.customer_id, None) if order.customer_id is not None else (False, 0, 0, 0)
        )
        if not fires and order.phone_identifier_id is not None:
            history_scope = "phone"
            fires, previous_orders, total_orders, cancelled_orders = history(
                order.customer_id, order.phone_identifier_id,
            )
        if not fires:
            return RiskRuleResult(score=0)

        cancellation_rate = cancelled_orders / total_orders

        event = RiskEvent(
            event_type=RiskEventType.HIGH_CANCEL_RATE,
            score_impact=self.profile.high_cancel_rate_score,
            event_data={
                "previous_orders": previous_orders,
                "finalized_orders": total_orders,
                "cancelled_orders": cancelled_orders,
                "cancellation_rate": cancellation_rate,
                "threshold": self.profile.high_cancel_rate_threshold,
                "history_scope": history_scope,
            },
        )

        return RiskRuleResult(
            score=self.profile.high_cancel_rate_score,
            event=event,
        )

    def evaluate_phone_reuse(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.phone_identifier_id is None:
            return RiskRuleResult(score=0)

        phone_orders = (
            self.order_repository.count_phone_orders(
                merchant_id=order.merchant_id,
                environment=order.environment,
                phone_identifier_id=order.phone_identifier_id,
                exclude_order_id=order.id,
            )
        )

        if phone_orders < self.profile.phone_reuse_threshold:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.PHONE_REUSED,
            score_impact=self.profile.phone_reuse_score,
            event_data={
                "previous_orders": phone_orders,
                "threshold": self.profile.phone_reuse_threshold,
            },
        )

        return RiskRuleResult(
            score=self.profile.phone_reuse_score,
            event=event,
        )

    def evaluate_device_reuse(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.device_identifier_id is None:
            return RiskRuleResult(score=0)

        device_orders = (
            self.order_repository.count_device_orders(
                merchant_id=order.merchant_id,
                environment=order.environment,
                device_identifier_id=order.device_identifier_id,
                exclude_order_id=order.id,
            )
        )

        if device_orders < self.profile.device_reuse_threshold:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.DEVICE_REUSED,
            score_impact=self.profile.device_reuse_score,
            event_data={
                "previous_orders": device_orders,
                "threshold": self.profile.device_reuse_threshold,
            },
        )

        return RiskRuleResult(
            score=self.profile.device_reuse_score,
            event=event,
        )

    def evaluate_address_reuse(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.address_identifier_id is None:
            return RiskRuleResult(score=0)

        address_orders = (
            self.order_repository.count_address_orders(
                merchant_id=order.merchant_id,
                environment=order.environment,
                address_identifier_id=order.address_identifier_id,
                exclude_order_id=order.id,
            )
        )

        if address_orders < self.profile.address_reuse_threshold:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.ADDRESS_REUSED,
            score_impact=self.profile.address_reuse_score,
            event_data={
                "previous_orders": address_orders,
                "threshold": self.profile.address_reuse_threshold,
            },
        )

        return RiskRuleResult(
            score=self.profile.address_reuse_score,
            event=event,
        )

    def evaluate_multiple_customers_same_phone(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.phone_identifier_id is None:
            return RiskRuleResult(score=0)

        customer_count = (
            self.order_repository
            .count_distinct_customers_for_phone(
                merchant_id=order.merchant_id,
                environment=order.environment,
                phone_identifier_id=order.phone_identifier_id,
                exclude_order_id=order.id,
                exclude_customer_id=order.customer_id,
            )
        ) + self._self_count(order.customer_id)

        if (
            customer_count
            < self.profile.multiple_customers_same_phone_threshold
        ):
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.MULTIPLE_CUSTOMERS_SAME_PHONE,
            score_impact=self.profile.multiple_customers_same_phone_score,
            event_data={
                "distinct_customers": customer_count,
                "threshold": (
                    self.profile
                    .multiple_customers_same_phone_threshold
                ),
            },
        )

        return RiskRuleResult(
            score=self.profile.multiple_customers_same_phone_score,
            event=event,
        )

    def evaluate_multiple_phones_same_device(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.device_identifier_id is None:
            return RiskRuleResult(score=0)

        phone_count = (
            self.order_repository
            .count_distinct_phones_for_device(
                merchant_id=order.merchant_id,
                environment=order.environment,
                device_identifier_id=order.device_identifier_id,
                exclude_order_id=order.id,
                exclude_phone_identifier_id=order.phone_identifier_id,
            )
        ) + self._self_count(order.phone_identifier_id)

        if (
            phone_count
            < self.profile.multiple_phones_same_device_threshold
        ):
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.MULTIPLE_PHONES_SAME_DEVICE,
            score_impact=self.profile.multiple_phones_same_device_score,
            event_data={
                "distinct_phones": phone_count,
                "threshold": (
                    self.profile
                    .multiple_phones_same_device_threshold
                ),
            },
        )

        return RiskRuleResult(
            score=self.profile.multiple_phones_same_device_score,
            event=event,
        )

    def evaluate_high_order_frequency(
        self,
        order: Order,
    ) -> RiskRuleResult:
        window_start = (
            order.created_at
            - timedelta(
                minutes=self.profile.high_order_frequency_window_minutes,
            )
        )

        order_count = (
            self.order_repository.count_orders_since(
                merchant_id=order.merchant_id,
                environment=order.environment,
                since=window_start,
                exclude_order_id=order.id,
            )
        )

        if order_count < self.profile.high_order_frequency_count:
            return RiskRuleResult(score=0)

        # Same time-of-day window on each of the previous N days, so normal
        # daily peaks are part of the baseline.
        baseline_orders = self.order_repository.count_orders_in_ranges(
            merchant_id=order.merchant_id,
            environment=order.environment,
            ranges=[
                (window_start - timedelta(days=day), order.created_at - timedelta(days=day))
                for day in range(1, self.TRAFFIC_BASELINE_DAYS + 1)
            ],
        )
        count = self.profile.high_order_frequency_count
        expected_per_window = baseline_orders / self.TRAFFIC_BASELINE_DAYS
        # With little comparable history a launch/promo cannot be told from
        # an attack at the normal bar, so demand a larger absolute burst. The
        # extra margin shrinks linearly to zero as history reaches `count`,
        # so one more historical order never moves the bar by a jump.
        history_gap = max(0.0, 1.0 - baseline_orders / count) if count else 0.0
        cold_start_floor = count * self.COLD_START_BURST_MULTIPLIER * history_gap
        spike_threshold = max(expected_per_window * self.TRAFFIC_SPIKE_MULTIPLIER, cold_start_floor, count - 1)
        baseline_status = "available" if history_gap == 0 else "insufficient"
        if order_count <= spike_threshold:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.HIGH_ORDER_FREQUENCY,
            score_impact=self.profile.high_order_frequency_score,
            event_data={
                "previous_orders_in_window": order_count,
                "window_minutes": (
                    self.profile.high_order_frequency_window_minutes
                ),
                "threshold": (
                    self.profile.high_order_frequency_count
                ),
                "expected_orders_in_window": round(expected_per_window, 3),
                "spike_multiplier": self.TRAFFIC_SPIKE_MULTIPLIER,
                "baseline": baseline_status,
                "spike_threshold": round(spike_threshold, 3),
            },
        )

        return RiskRuleResult(
            score=self.profile.high_order_frequency_score,
            event=event,
        )

    def evaluate_new_device(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if (
            order.customer_id is None
            or order.device_identifier_id is None
        ):
            return RiskRuleResult(score=0)

        previous_customer_orders, orders_with_device, previous_orders_on_device = (
            self.order_repository.customer_device_history(
                merchant_id=order.merchant_id,
                environment=order.environment,
                customer_id=order.customer_id,
                device_identifier_id=order.device_identifier_id,
                exclude_order_id=order.id,
                before=order.created_at,
            )
        )

        # "New" needs a known old device: history that never carried a
        # fingerprint (store integrations, API calls without one) says nothing
        # about which device this buyer normally uses.
        if orders_with_device < self.profile.new_device_customer_min_orders:
            return RiskRuleResult(score=0)

        if previous_orders_on_device > 0:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.NEW_DEVICE,
            score_impact=self.profile.new_device_score,
            event_data={
                "customer_previous_orders": previous_customer_orders,
                "customer_device_orders": previous_orders_on_device,
                "customer_orders_with_known_device": orders_with_device,
                "minimum_customer_orders": (
                    self.profile.new_device_customer_min_orders
                ),
            },
        )

        return RiskRuleResult(
            score=self.profile.new_device_score,
            event=event,
        )

    def evaluate_multiple_customers_same_ip(
        self,
        order: Order,
        network_result: NetworkIntelResult | None = None,
    ) -> RiskRuleResult:
        if not order.ip_address:
            return RiskRuleResult(score=0)
        # Mobile carriers put many unrelated shoppers behind one address
        # (CGNAT). Over a 7-day window that is normal; the short-window burst
        # rule still catches a real ring on one mobile IP.
        if is_mobile_network(network_result):
            return RiskRuleResult(score=0)

        customer_count = self._windowed(
            self.order_repository.count_distinct_customers_for_ip,
            order,
            timedelta(days=SHARED_IP_WINDOW_DAYS),
            merchant_id=order.merchant_id,
            environment=order.environment,
            ip_address=order.ip_address,
            exclude_order_id=order.id,
            exclude_customer_id=order.customer_id,
        ) + self._self_count(order.customer_id)

        if (
            customer_count
            < self.profile.multiple_customers_same_ip_threshold
        ):
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.MULTIPLE_CUSTOMERS_SAME_IP,
            score_impact=self.profile.multiple_customers_same_ip_score,
            event_data={
                "distinct_customers": customer_count,
                "threshold": (
                    self.profile.multiple_customers_same_ip_threshold
                ),
                "window_days": SHARED_IP_WINDOW_DAYS,
            },
        )

        return RiskRuleResult(
            score=self.profile.multiple_customers_same_ip_score,
            event=event,
        )

    def evaluate_high_ip_frequency(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if not order.ip_address:
            return RiskRuleResult(score=0)

        order_count = self._windowed(
            self.order_repository.count_orders_for_ip_since,
            order,
            timedelta(minutes=self.profile.high_ip_frequency_window_minutes),
            merchant_id=order.merchant_id,
            environment=order.environment,
            ip_address=order.ip_address,
            exclude_order_id=order.id,
        )

        if (
            order_count
            < self.profile.high_ip_frequency_count
        ):
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.HIGH_IP_FREQUENCY,
            score_impact=self.profile.high_ip_frequency_score,
            event_data={
                "previous_orders_in_window": order_count,
                "window_minutes": (
                    self.profile.high_ip_frequency_window_minutes
                ),
                "threshold": self.profile.high_ip_frequency_count,
            },
        )

        return RiskRuleResult(
            score=self.profile.high_ip_frequency_score,
            event=event,
        )

    def evaluate_duplicate_order_pattern(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if order.phone_identifier_id is None:
            return RiskRuleResult(score=0)

        window_start = order.created_at - timedelta(
            minutes=self.profile.duplicate_order_window_minutes
        )
        previous_similar_orders = self.order_repository.count_recent_similar_orders(
            merchant_id=order.merchant_id,
            environment=order.environment,
            phone_identifier_id=order.phone_identifier_id,
            address_identifier_id=order.address_identifier_id,
            total_amount=order.total_amount,
            since=window_start,
            exclude_order_id=order.id,
        )

        if previous_similar_orders == 0:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.DUPLICATE_ORDER_PATTERN,
            score_impact=self.profile.duplicate_order_score,
            event_data={
                "previous_similar_orders": previous_similar_orders,
                "window_minutes": self.profile.duplicate_order_window_minutes,
            },
        )
        return RiskRuleResult(score=self.profile.duplicate_order_score, event=event)

    def evaluate_burst_network_activity(
        self,
        order: Order,
    ) -> RiskRuleResult:
        if not order.ip_address:
            return RiskRuleResult(score=0)

        window = timedelta(minutes=self.profile.burst_ip_window_minutes)
        distinct_customers = self._windowed(
            self.order_repository.count_distinct_customers_for_ip,
            order,
            window,
            merchant_id=order.merchant_id,
            environment=order.environment,
            ip_address=order.ip_address,
            exclude_order_id=order.id,
            exclude_customer_id=order.customer_id,
        ) + self._self_count(order.customer_id)
        distinct_phones = self._windowed(
            self.order_repository.count_distinct_phones_for_ip_since,
            order,
            window,
            merchant_id=order.merchant_id,
            ip_address=order.ip_address,
            environment=order.environment,
            exclude_order_id=order.id,
            exclude_phone_identifier_id=order.phone_identifier_id,
        ) + self._self_count(order.phone_identifier_id)

        if (
            distinct_customers < self.profile.burst_ip_customer_threshold
            or distinct_phones < self.profile.burst_ip_phone_threshold
        ):
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.BURST_NETWORK_ACTIVITY,
            score_impact=self.profile.burst_ip_score,
            event_data={
                "distinct_customers": distinct_customers,
                "distinct_phones": distinct_phones,
                "window_minutes": self.profile.burst_ip_window_minutes,
                "customer_threshold": self.profile.burst_ip_customer_threshold,
                "phone_threshold": self.profile.burst_ip_phone_threshold,
            },
        )
        return RiskRuleResult(score=self.profile.burst_ip_score, event=event)

    def evaluate_customer_velocity(self, order: Order) -> RiskRuleResult:
        if order.customer_id is None:
            return RiskRuleResult(score=0)
        count = self._windowed(
            self.order_repository.count_customer_orders_since,
            order,
            timedelta(minutes=self.profile.customer_velocity_window_minutes),
            merchant_id=order.merchant_id, customer_id=order.customer_id,
            exclude_order_id=order.id, environment=order.environment,
        )
        if count < self.profile.customer_velocity_count:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.customer_velocity_score,
            event=RiskEvent(
                event_type=RiskEventType.HIGH_CUSTOMER_VELOCITY,
                score_impact=self.profile.customer_velocity_score,
                event_data={"previous_orders_in_window": count, "window_minutes": self.profile.customer_velocity_window_minutes, "threshold": self.profile.customer_velocity_count},
            ),
        )

    def evaluate_phone_velocity(self, order: Order) -> RiskRuleResult:
        if order.phone_identifier_id is None:
            return RiskRuleResult(score=0)
        count = self._windowed(
            self.order_repository.count_phone_orders_since,
            order,
            timedelta(minutes=self.profile.phone_velocity_window_minutes),
            merchant_id=order.merchant_id, phone_identifier_id=order.phone_identifier_id,
            exclude_order_id=order.id, environment=order.environment,
        )
        if count < self.profile.phone_velocity_count:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.phone_velocity_score,
            event=RiskEvent(
                event_type=RiskEventType.HIGH_PHONE_VELOCITY,
                score_impact=self.profile.phone_velocity_score,
                event_data={"previous_orders_in_window": count, "window_minutes": self.profile.phone_velocity_window_minutes, "threshold": self.profile.phone_velocity_count},
            ),
        )

    def evaluate_device_velocity(self, order: Order) -> RiskRuleResult:
        if order.device_identifier_id is None:
            return RiskRuleResult(score=0)
        count = self._windowed(
            self.order_repository.count_device_orders_since,
            order,
            timedelta(minutes=self.profile.device_velocity_window_minutes),
            merchant_id=order.merchant_id, device_identifier_id=order.device_identifier_id,
            exclude_order_id=order.id, environment=order.environment,
        )
        if count < self.profile.device_velocity_count:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.device_velocity_score,
            event=RiskEvent(
                event_type=RiskEventType.HIGH_DEVICE_VELOCITY,
                score_impact=self.profile.device_velocity_score,
                event_data={"previous_orders_in_window": count, "window_minutes": self.profile.device_velocity_window_minutes, "threshold": self.profile.device_velocity_count},
            ),
        )

    def evaluate_multiple_customers_same_address(self, order: Order) -> RiskRuleResult:
        if order.address_identifier_id is None:
            return RiskRuleResult(score=0)
        count = self.order_repository.count_distinct_customers_for_address(
            merchant_id=order.merchant_id, address_identifier_id=order.address_identifier_id,
            exclude_order_id=order.id, environment=order.environment,
            exclude_customer_id=order.customer_id,
        ) + self._self_count(order.customer_id)
        if count < self.profile.multiple_customers_same_address_threshold:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.multiple_customers_same_address_score,
            event=RiskEvent(
                event_type=RiskEventType.MULTIPLE_CUSTOMERS_SAME_ADDRESS,
                score_impact=self.profile.multiple_customers_same_address_score,
                event_data={"distinct_customers": count, "threshold": self.profile.multiple_customers_same_address_threshold},
            ),
        )

    def evaluate_multiple_customers_same_device(self, order: Order) -> RiskRuleResult:
        if order.device_identifier_id is None:
            return RiskRuleResult(score=0)
        count = self.order_repository.count_distinct_customers_for_device(
            merchant_id=order.merchant_id, device_identifier_id=order.device_identifier_id,
            exclude_order_id=order.id, environment=order.environment,
            exclude_customer_id=order.customer_id,
        ) + self._self_count(order.customer_id)
        if count < self.profile.multiple_customers_same_device_threshold:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.multiple_customers_same_device_score,
            event=RiskEvent(
                event_type=RiskEventType.MULTIPLE_CUSTOMERS_SAME_DEVICE,
                score_impact=self.profile.multiple_customers_same_device_score,
                event_data={"distinct_customers": count, "threshold": self.profile.multiple_customers_same_device_threshold},
            ),
        )

    def evaluate_network_reputation(self, order: Order, network_result: NetworkIntelResult | None) -> RiskRuleResult:
        if network_result is None or network_result.fraud_score is None:
            return RiskRuleResult(score=0)
        if network_result.fraud_score < self.profile.high_ip_reputation_threshold:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.high_ip_reputation_score,
            event=RiskEvent(
                event_type=RiskEventType.HIGH_IP_REPUTATION,
                score_impact=self.profile.high_ip_reputation_score,
                event_data={"fraud_score": network_result.fraud_score, "threshold": self.profile.high_ip_reputation_threshold, "provider": network_result.provider, "usage_type": network_result.usage_type},
            ),
        )

    def evaluate_bot_activity(self, order: Order, network_result: NetworkIntelResult | None) -> RiskRuleResult:
        if network_result is None or not network_result.bot_status:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.bot_activity_score,
            event=RiskEvent(
                event_type=RiskEventType.BOT_ACTIVITY,
                score_impact=self.profile.bot_activity_score,
                event_data={"bot_status": True, "provider": network_result.provider},
            ),
        )

    def evaluate_tor(self, order: Order, network_result: NetworkIntelResult | None) -> RiskRuleResult:
        if network_result is None or not network_result.tor:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.tor_score,
            event=RiskEvent(
                event_type=RiskEventType.TOR_DETECTED,
                score_impact=self.profile.tor_score,
                event_data={"tor": True, "provider": network_result.provider},
            ),
        )


    def _global_reputation(
        self,
        order: Order,
        *,
        column,
        value,
        event_type: RiskEventType,
        min_orders: int,
        min_merchants: int,
        bad_rate_threshold: float,
        score: int,
        since=None,
    ) -> RiskRuleResult:
        total, merchants, bad, bad_merchants, _ = self._global(order, column, value, since)
        if total < min_orders or merchants < min_merchants:
            return RiskRuleResult(score=0)
        if bad_merchants < self.profile.global_reputation_min_bad_merchants:
            return RiskRuleResult(score=0)
        if bad / total < bad_rate_threshold:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=event_type,
                score_impact=score,
                event_data={
                    "scope": "global",
                    "signal_strength": "high",
                    "evidence": "cross_merchant_reputation",
                },
            ),
        )

    def _global(self, order: Order, column, value, since=None) -> tuple[int, int, int, int, int]:
        """Cross-merchant counts, read once per identifier and order."""
        key = (column.key, value, since)
        if key not in self._global_counts:
            self._global_counts[key] = self.order_repository.global_reputation_counts(
                column, value, exclude_order_id=order.id, since=since,
            )
        return self._global_counts[key]

    # A phone that reliably accepts its deliveries at several merchants is a
    # real buyer even on its first order here.
    GLOBAL_TRUST_MIN_ORDERS = 5
    GLOBAL_TRUST_MIN_MERCHANTS = 2
    GLOBAL_TRUST_MAX_BAD_RATE = 0.10
    GLOBAL_TRUST_SCORE = -10

    def evaluate_global_phone_trust(self, order: Order) -> RiskRuleResult:
        if order.phone_identifier_id is None or order.environment != "live":
            return RiskRuleResult(score=0)
        total, _, bad, _, good_merchants = self._global(order, Order.phone_identifier_id, order.phone_identifier_id)
        if total < self.GLOBAL_TRUST_MIN_ORDERS or good_merchants < self.GLOBAL_TRUST_MIN_MERCHANTS:
            return RiskRuleResult(score=0)
        if bad / total > self.GLOBAL_TRUST_MAX_BAD_RATE:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.GLOBAL_TRUST_SCORE,
            event=RiskEvent(
                event_type=RiskEventType.GLOBAL_PHONE_TRUST,
                score_impact=self.GLOBAL_TRUST_SCORE,
                event_data={
                    "scope": "global",
                    "evidence": "cross_merchant_deliveries",
                    "minimum_orders": self.GLOBAL_TRUST_MIN_ORDERS,
                    "minimum_merchants": self.GLOBAL_TRUST_MIN_MERCHANTS,
                },
            ),
        )

    # Ignoring one confirmation request happens; ignoring them repeatedly,
    # and more often than answering, is how unreachable/fake numbers look.
    UNANSWERED_MIN_ORDERS = 2

    def evaluate_unanswered_confirmations(self, order: Order) -> RiskRuleResult:
        if order.phone_identifier_id is None:
            return RiskRuleResult(score=0)
        unanswered, answered = self.order_repository.phone_confirmation_history(
            merchant_id=order.merchant_id,
            environment=order.environment,
            phone_identifier_id=order.phone_identifier_id,
            exclude_order_id=order.id,
        )
        if unanswered < self.UNANSWERED_MIN_ORDERS or unanswered <= answered:
            return RiskRuleResult(score=0)
        score = self.profile.unanswered_confirmation_score
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=RiskEventType.UNANSWERED_CONFIRMATIONS,
                score_impact=score,
                event_data={
                    "unanswered_orders": unanswered,
                    "answered_orders": answered,
                    "minimum_unanswered": self.UNANSWERED_MIN_ORDERS,
                },
            ),
        )

    def evaluate_address_verification(self, order: Order) -> RiskRuleResult:
        """Wilaya or commune that exists nowhere in the official list. A known
        commune filed under the wrong wilaya is ADDRESS_LOCATION_MISMATCH's
        job; a near-miss spelling or a commune name with extra words is
        accepted as that commune."""
        address = order.address_identifier
        if address is None:
            return RiskRuleResult(score=0)
        check = verify_location(address.wilaya, address.commune)
        if check["level"] == "none":
            issue = "unknown_wilaya"
        elif check["commune_match"] == "unknown":
            issue = "unknown_commune"
        else:
            return RiskRuleResult(score=0)
        score = self.profile.unverified_address_score
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=RiskEventType.ADDRESS_UNVERIFIED,
                score_impact=score,
                event_data={
                    "issue": issue, "level": check["level"],
                    "wilaya": address.wilaya, "commune": address.commune,
                    "wilaya_code": check["wilaya_code"],
                },
            ),
        )

    def evaluate_remote_wilaya(self, order: Order) -> RiskRuleResult:
        address = order.address_identifier
        if address is None:
            return RiskRuleResult(score=0)
        code = remote_wilaya(address.wilaya)
        if code is None:
            return RiskRuleResult(score=0)
        score = self.profile.remote_wilaya_score
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=RiskEventType.REMOTE_DELIVERY_ZONE,
                score_impact=score,
                event_data={"wilaya_code": code, "wilaya": wilaya_name(code) or address.wilaya},
            ),
        )

    def evaluate_global_phone_reputation(self, order: Order) -> RiskRuleResult:
        if order.phone_identifier_id is None or order.environment != "live":
            return RiskRuleResult(score=0)
        return self._global_reputation(
            order,
            column=Order.phone_identifier_id,
            value=order.phone_identifier_id,
            event_type=RiskEventType.GLOBAL_PHONE_REPUTATION,
            min_orders=self.profile.global_phone_min_orders,
            min_merchants=self.profile.global_phone_min_merchants,
            bad_rate_threshold=self.profile.global_phone_bad_rate_threshold,
            score=self.profile.global_phone_score,
        )

    def evaluate_global_device_reputation(self, order: Order) -> RiskRuleResult:
        if order.device_identifier_id is None or order.environment != "live":
            return RiskRuleResult(score=0)
        return self._global_reputation(
            order,
            column=Order.device_identifier_id,
            value=order.device_identifier_id,
            event_type=RiskEventType.GLOBAL_DEVICE_REPUTATION,
            min_orders=self.profile.global_device_min_orders,
            min_merchants=self.profile.global_device_min_merchants,
            bad_rate_threshold=self.profile.global_device_bad_rate_threshold,
            score=self.profile.global_device_score,
        )

    def evaluate_global_ip_reputation(self, order: Order, network_result: NetworkIntelResult | None = None) -> RiskRuleResult:
        if not order.ip_address or order.environment != "live":
            return RiskRuleResult(score=0)
        # A CGNAT mobile address is shared by a whole region's subscribers;
        # its cross-merchant history is not this shopper's history.
        if is_mobile_network(network_result):
            return RiskRuleResult(score=0)
        return self._global_reputation(
            order,
            column=Order.ip_address,
            value=order.ip_address,
            event_type=RiskEventType.GLOBAL_IP_REPUTATION,
            min_orders=self.profile.global_ip_min_orders,
            min_merchants=self.profile.global_ip_min_merchants,
            bad_rate_threshold=self.profile.global_ip_bad_rate_threshold,
            score=self.profile.global_ip_score,
            # Addresses are reassigned: only recent history describes whoever
            # holds this IP today.
            since=order.created_at - timedelta(days=GLOBAL_IP_WINDOW_DAYS),
        )

    def evaluate_unusual_order_quantity(self, order: Order, business_context: dict | None) -> RiskRuleResult:
        if not business_context or business_context.get("item_count", 0) <= 0:
            return RiskRuleResult(score=0)
        baseline = business_context.get("quantity_baseline") or {}
        sample_size = int(baseline.get("sample_size") or 0)
        p95 = baseline.get("p95")
        if sample_size < self.profile.business_context_min_orders or p95 is None:
            return RiskRuleResult(score=0)
        current = int(business_context.get("total_quantity") or 0)
        median_value = float(baseline.get("median") or 0)
        historical_threshold = max(
            float(p95) * self.profile.business_context_quantity_multiplier,
            median_value * 2.0,
        )
        recent = baseline.get("recent") or {}
        recent_sample_size = int(recent.get("sample_size") or 0)
        recent_p95 = recent.get("p95")
        recent_median = float(recent.get("median") or 0)
        recent_threshold = None
        if recent_sample_size >= int(baseline.get("recent_min_samples") or 0) and recent_p95 is not None:
            recent_threshold = max(
                float(recent_p95) * self.profile.business_context_quantity_multiplier,
                recent_median * 2.0,
            )
        threshold = max(historical_threshold, recent_threshold or 0.0)
        if current <= threshold:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.unusual_quantity_score,
            event=RiskEvent(
                event_type=RiskEventType.UNUSUAL_ORDER_QUANTITY,
                score_impact=self.profile.unusual_quantity_score,
                event_data={
                    "current_total_quantity": current,
                    "baseline_p95": p95,
                    "baseline_median": baseline.get("median"),
                    "threshold": threshold,
                    "historical_threshold": historical_threshold,
                    "recent_threshold": recent_threshold,
                    "recent_sample_size": recent_sample_size,
                    "baseline_confidence": business_context.get("baseline_confidence"),
                    "baseline_key": business_context.get("baseline_key"),
                    "sample_size": sample_size,
                    "baseline_scope": business_context.get("baseline_scope"),
                    "category": business_context.get("baseline_category"),
                },
            ),
        )

    def evaluate_unusual_order_value(self, order: Order, business_context: dict | None) -> RiskRuleResult:
        if not business_context or business_context.get("item_count", 0) <= 0:
            return RiskRuleResult(score=0)
        baseline = business_context.get("value_baseline") or {}
        sample_size = int(baseline.get("sample_size") or 0)
        p95 = baseline.get("p95")
        if sample_size < self.profile.business_context_min_orders or p95 is None:
            return RiskRuleResult(score=0)
        current = float(business_context.get("items_subtotal") or 0)
        median_value = float(baseline.get("median") or 0)
        historical_threshold = max(
            float(p95) * self.profile.business_context_value_multiplier,
            median_value * 2.5,
        )
        recent = baseline.get("recent") or {}
        recent_sample_size = int(recent.get("sample_size") or 0)
        recent_p95 = recent.get("p95")
        recent_median = float(recent.get("median") or 0)
        recent_threshold = None
        if recent_sample_size >= int(baseline.get("recent_min_samples") or 0) and recent_p95 is not None:
            recent_threshold = max(
                float(recent_p95) * self.profile.business_context_value_multiplier,
                recent_median * 2.5,
            )
        threshold = max(historical_threshold, recent_threshold or 0.0)
        if current <= threshold:
            return RiskRuleResult(score=0)
        return RiskRuleResult(
            score=self.profile.unusual_value_score,
            event=RiskEvent(
                event_type=RiskEventType.UNUSUAL_ORDER_VALUE,
                score_impact=self.profile.unusual_value_score,
                event_data={
                    "current_items_subtotal": current,
                    "baseline_p95": p95,
                    "baseline_median": baseline.get("median"),
                    "threshold": threshold,
                    "historical_threshold": historical_threshold,
                    "recent_threshold": recent_threshold,
                    "recent_sample_size": recent_sample_size,
                    "baseline_confidence": business_context.get("baseline_confidence"),
                    "baseline_key": business_context.get("baseline_key"),
                    "sample_size": sample_size,
                    "baseline_scope": business_context.get("baseline_scope"),
                    "category": business_context.get("baseline_category"),
                },
            ),
        )

    def evaluate_identity_quality(self, order: Order, submitted_address: str | None = None) -> RiskRuleResult:
        if self.profile.low_quality_identity_score <= 0:  # disabled by the merchant
            return RiskRuleResult(score=0)
        # The street exactly as typed (the stored address key is normalized and
        # joined with commune/wilaya, so it cannot be judged reliably).
        issues = identity_quality_issues(order.first_name, order.last_name, submitted_address)
        if not issues:
            return RiskRuleResult(score=0)
        score = self.profile.low_quality_identity_score
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=RiskEventType.LOW_QUALITY_IDENTITY,
                score_impact=score,
                event_data={"issues": issues},
            ),
        )

    def evaluate_phone_pattern(self, order: Order) -> RiskRuleResult:
        if self.profile.suspicious_phone_score <= 0:
            return RiskRuleResult(score=0)
        phone = order.phone_identifier.phone if order.phone_identifier is not None else None
        issues = phone_issues(phone or "")
        if not issues:
            return RiskRuleResult(score=0)
        score = self.profile.suspicious_phone_score
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=RiskEventType.SUSPICIOUS_PHONE_NUMBER,
                score_impact=score,
                event_data={"issues": issues},
            ),
        )

    def evaluate_address_location(self, order: Order) -> RiskRuleResult:
        address = order.address_identifier
        if address is None or self.profile.address_location_mismatch_score <= 0:
            return RiskRuleResult(score=0)
        evidence = location_mismatch(address.wilaya, address.commune)
        if evidence is None:
            return RiskRuleResult(score=0)
        score = self.profile.address_location_mismatch_score
        return RiskRuleResult(
            score=score,
            event=RiskEvent(
                event_type=RiskEventType.ADDRESS_LOCATION_MISMATCH,
                score_impact=score,
                event_data={"wilaya": address.wilaya, "commune": address.commune, **evidence},
            ),
        )

    def evaluate_vpn(
        self,
        order: Order,
        network_result: NetworkIntelResult | None,
    ) -> RiskRuleResult:
        if network_result is None:
            return RiskRuleResult(score=0)

        if not network_result.vpn:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.VPN_DETECTED,
            score_impact=self.profile.vpn_score,
            event_data={
                "vpn": True,
            },
        )

        return RiskRuleResult(
            score=self.profile.vpn_score,
            event=event,
        )

    def evaluate_proxy(
        self,
        order: Order,
        network_result: NetworkIntelResult | None,
    ) -> RiskRuleResult:
        if network_result is None:
            return RiskRuleResult(score=0)

        if not network_result.proxy or network_result.vpn:
            return RiskRuleResult(score=0)

        event = RiskEvent(
            event_type=RiskEventType.PROXY_DETECTED,
            score_impact=self.profile.proxy_score,
            event_data={
                "proxy": True,
            },
        )

        return RiskRuleResult(
            score=self.profile.proxy_score,
            event=event,
        )

    def evaluate_all(
        self,
        order: Order,
        network_result: NetworkIntelResult | None = None,
        business_context: dict | None = None,
        submitted_address: str | None = None,
    ) -> list[RiskRuleResult]:
        results = [
            self.evaluate_high_cancel_rate(order),
            self.evaluate_phone_reuse(order),
            self.evaluate_device_reuse(order),
            self.evaluate_address_reuse(order),
            self.evaluate_multiple_customers_same_phone(order),
            self.evaluate_multiple_phones_same_device(order),
            self.evaluate_high_order_frequency(order),
            self.evaluate_new_device(order),
            self.evaluate_multiple_customers_same_ip(order, network_result),
            self.evaluate_high_ip_frequency(order),
            self.evaluate_duplicate_order_pattern(order),
            self.evaluate_burst_network_activity(order),
            self.evaluate_customer_velocity(order),
            self.evaluate_phone_velocity(order),
            self.evaluate_device_velocity(order),
            self.evaluate_multiple_customers_same_address(order),
            self.evaluate_multiple_customers_same_device(order),
            self.evaluate_vpn(order, network_result),
            self.evaluate_proxy(order, network_result),
            self.evaluate_tor(order, network_result),
            self.evaluate_network_reputation(order, network_result),
            self.evaluate_bot_activity(order, network_result),
            self.evaluate_global_phone_reputation(order),
            self.evaluate_global_device_reputation(order),
            self.evaluate_global_ip_reputation(order, network_result),
            self.evaluate_unusual_order_quantity(order, business_context),
            self.evaluate_unusual_order_value(order, business_context),
            self.evaluate_trusted_history(order),
            self.evaluate_identity_quality(order, submitted_address),
            self.evaluate_phone_pattern(order),
            self.evaluate_address_location(order),
            self.evaluate_address_verification(order),
            self.evaluate_remote_wilaya(order),
            self.evaluate_unanswered_confirmations(order),
            self.evaluate_global_phone_trust(order),
        ]
        # A weight of 0 is how a merchant turns a signal off. A disabled signal
        # must not be reported, and must not feed combined signals either.
        return [
            RiskRuleResult(score=0) if result.event is not None and result.event.score_impact == 0 else result
            for result in results
        ]