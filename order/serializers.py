from decimal import Decimal

from django.db import transaction
from rest_framework import serializers
from rest_framework.reverse import reverse

from cart.models import Cart
from cart.serializers import CartItemSerializer, CartSummarySerializer
from core.choices import OrderStatus, PaymentStatus, Status
from order.models import (
    Address,
    DeliveryMethod,
    Order,
    OrderItem,
)
from payments.models import PaymentMethod
from payments.payment_service import PaymentService
from payments.serializers import PaymentMethodSerializer


class AddressSerializer(serializers.ModelSerializer):
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())
    create_address_url = serializers.SerializerMethodField(read_only=True)
    update_address_url = serializers.SerializerMethodField(read_only=True)
    delete_address_url = serializers.SerializerMethodField(read_only=True)

    def get_create_address_url(self, obj):
        request = self.context.get("request")
        url = reverse("address_create", request=request)
        return url

    def get_update_address_url(self, obj):
        request = self.context.get("request")
        url = (
            reverse("address_update_delete", kwargs={"pk": obj.id}, request=request)
            if obj
            else None
        )
        return url

    def get_delete_address_url(self, obj):
        return self.get_update_address_url(obj)

    class Meta:
        model = Address
        fields = [
            "id",
            "user",
            "first_name",
            "last_name",
            "phone_number",
            "alternative_phone_number",
            "delivery_address",
            "email",
            "city",
            "state",
            "country",
            "address_type",
            "is_default",
            "additional_info",
            "create_address_url",
            "delete_address_url",
            "update_address_url",
        ]
        read_only_fields = ["id"]


class DeliveryMethodSerializer(serializers.ModelSerializer):
    name_display = serializers.CharField(source="get_name_display", read_only=True)

    class Meta:
        model = DeliveryMethod
        fields = [
            "id",
            "name",
            "name_display",
            "description",
            "cost",
            "estimated_date",
            "status",
            "is_selected",
        ]
        read_only_fields = ("id", "name_display", "estimated_date")


class OrderSummarySerializer(CartSummarySerializer):
    shipping_fee = serializers.SerializerMethodField()

    def get_shipping_fee(self, obj):
        request = self.context.get("request")
        user = request.user
        delivery_method_id = request.query_params.get("delivery_method_id")

        delivery_method_object = (
            DeliveryMethod.objects.get(id=delivery_method_id)
            if delivery_method_id
            else None
        )
        cost = (
            delivery_method_object.cost if delivery_method_object else Decimal("0.00")
        )

        return cost


class CheckoutPreviewSerializer(serializers.ModelSerializer):
    delivery_address = serializers.SerializerMethodField()
    delivery_methods = serializers.SerializerMethodField()
    items = CartItemSerializer(many=True)
    payment_methods = serializers.SerializerMethodField()

    order_summary = OrderSummarySerializer(source="*")
    place_order_url = serializers.SerializerMethodField()

    def get_delivery_address(
        self, obj
    ):  # NOTE: The obj here is the object passed to the particular serializer class from the views we are under and if no object is passed to it from the views, then the obj=None
        request = self.context.get("request")
        user = request.user

        if request and request.user.is_authenticated:
            queryset = Address.objects.filter(user=user)
            queryset_serialized = AddressSerializer(
                queryset, many=True, context=self.context
            ).data
            return queryset_serialized
        return []

    def get_delivery_methods(self, obj):
        queryset = DeliveryMethod.objects.filter(status=Status.ACTIVE)
        serialized_queryset = DeliveryMethodSerializer(
            queryset, many=True, context=self.context
        ).data
        return serialized_queryset

    def get_payment_methods(self, obj):
        queryset = PaymentMethod.objects.filter(status=Status.ACTIVE)
        serialized_queryset = PaymentMethodSerializer(
            queryset, many=True, context=self.context
        ).data
        return serialized_queryset

    def get_place_order_url(self, obj):
        request = self.context.get("request")
        url = reverse("place_order", request=request)
        return url

    class Meta:
        model = Cart
        fields = [
            "place_order_url",
            "delivery_address",
            "delivery_methods",
            "items",
            "payment_methods",
            "order_summary",
        ]


class CreateOrderFromCartSerializer(serializers.ModelSerializer):
    delivery_address_id = serializers.UUIDField(required=True, write_only=True)
    delivery_method_id = serializers.IntegerField(required=True, write_only=True)
    payment_method_id = serializers.UUIDField(required=True, write_only=True)

    authorization_url = serializers.CharField(read_only=True)
    payment_reference = serializers.CharField(read_only=True)
    message = serializers.CharField(read_only=True)
    date_created = serializers.DateTimeField(
        source="created_at", format="%a %d, %b.", read_only=True
    )

    def validate_delivery_method_id(self, value):
        try:
            return DeliveryMethod.objects.get(id=value)
        except DeliveryMethod.DoesNotExist:
            raise serializers.ValidationError("Delivery method not found.")

    def validate_delivery_address_id(self, value):
        user = self.context.get("request").user
        try:
            return Address.objects.get(id=value, user=user)
        except Address.DoesNotExist:
            raise serializers.ValidationError(
                "Delivery address not found for the current user."
            )

    def validate_payment_method_id(self, value):
        try:
            return PaymentMethod.objects.get(id=value)
        except PaymentMethod.DoesNotExist:
            raise serializers.ValidationError("Payment method not found.")

    def create(self, validated_data):
        request = self.context.get("request")
        user = request.user

        delivery_address_obj = validated_data.pop("delivery_address_id")
        payment_method_obj = validated_data.pop("payment_method_id")
        delivery_method_obj = validated_data.pop("delivery_method_id")

        shipping_address = AddressSerializer(delivery_address_obj).data
        for redundant_key in (
            "create_address_url",
            "update_address_url",
            "delete_address_url",
            "id",
            "is_default",
        ):
            shipping_address.pop(redundant_key, None)

        with transaction.atomic():
            cart = Cart.objects.filter(user=user).select_for_update().first()
            if not cart or not cart.items.exists():
                raise serializers.ValidationError({"message": "Your cart is empty."})

            cart_items = list(cart.items.select_related("content_type").all())

            order_sub_total = Decimal("0.00")
            order_total_discount = Decimal("0.00")
            order_total_items_count = 0

            order_item_instances = []
            stock_errors = []

            for cart_item in cart_items:
                variant_obj = cart_item.content_object
                quantity = cart_item.quantity

                from utils.core.core import CatalogUtils  # isort: skip

                catalog_item = CatalogUtils.get_catalog_item(cart_item)
                item_name = getattr(catalog_item, "name", "Unnamed Item")

                # Guard: fail fast before Order creation & cart clearing
                available_stock = getattr(variant_obj, "stock", None)

                if available_stock is not None and available_stock < quantity:
                    stock_errors.append(
                        f"'{item_name}' only has {available_stock} left in stock but (requested {quantity} in cart)."
                    )
                    continue

                unit_price = variant_obj.calculate_variant_actual_unit_price
                unit_discount = variant_obj.calculate_variant_discount or Decimal(
                    "0.00"
                )
                unit_discounted_price = variant_obj.calculate_variant_discounted_price
                # Line item computations (Immutable Financial Contract)
                sub_total = unit_price * quantity
                total_discount = unit_discount * quantity
                total_amount = unit_discounted_price * quantity

                order_sub_total += sub_total
                order_total_discount += total_discount
                order_total_items_count += quantity

                image_url = getattr(
                    variant_obj, "get_variant_pry_image", None
                ) or getattr(
                    getattr(variant_obj, "variant", None), "get_variant_pry_image", None
                )

                item_sku = getattr(variant_obj, "sku", "") or ""

                variant_details = {}

                if hasattr(variant_obj, "size") and variant_obj.size:
                    variant_details["size"] = (
                        variant_obj.get_size_display() or variant_obj.size
                    )

                if hasattr(variant_obj, "variant") and hasattr(
                    variant_obj.variant, "color"
                ):
                    variant_details["color"] = (
                        variant_obj.variant.get_color_display()
                        or variant_obj.variant.color
                    )

                elif hasattr(variant_obj, "color") and variant_obj.color:
                    variant_details["color"] = (
                        variant_obj.get_color_display() or variant_obj.color
                    )

                order_item_instances.append(
                    OrderItem(
                        content_type=cart_item.content_type,
                        object_id=cart_item.object_id,
                        name=item_name,
                        sku=item_sku,
                        variant_details=variant_details,
                        quantity=quantity,
                        image=image_url,
                        unit_price=unit_price,
                        unit_discount=unit_discount,
                        total_discount=total_discount,
                        sub_total=sub_total,
                        total_amount=total_amount,
                    )
                )

            if stock_errors:
                raise serializers.ValidationError({"items": stock_errors})

            shipping_fee = delivery_method_obj.cost
            final_order_total = (order_sub_total + shipping_fee) - order_total_discount

            order = Order.objects.create(
                user=user,
                shipping_address_snapshot=shipping_address,
                delivery_method_name=delivery_method_obj.name,
                estimated_delivery_day=delivery_method_obj.estimated_date,
                payment_method_name=payment_method_obj.code,
                shipping_fee=shipping_fee,
                sub_total_amount=order_sub_total,
                total_discount=order_total_discount,
                total_items=order_total_items_count,
                total_amount=final_order_total,
            )

            for order_item in order_item_instances:
                order_item.order = order

            OrderItem.objects.bulk_create(order_item_instances)

        payment_service = PaymentService()
        callback_url = reverse("payment_callback", request=request)
        error_detail = None

        try:
            result = payment_service.create_and_initialize_order_payment(
                order=order,
                user=user,
                method_code=payment_method_obj.code,
                callback_url=callback_url,
                currency="NGN",
            )

            if not result.get("success"):
                error_detail = result.get("data", {}).get(
                    "detail", "Payment Initialization failed"
                )

        except ValueError as exc:
            error_detail = str(exc)

        if error_detail:
            with transaction.atomic():
                order.payments.all().delete()
                order.delete()
            raise serializers.ValidationError({"message": error_detail})

        cart.items.all().delete()

        data = result.get("data", {})

        if "authorization_url" in data:
            order.authorization_url = data["authorization_url"]
        if "reference" in data:
            order.payment_reference = data["reference"]
        if "message" in data:
            order.message = data["message"]

        return order

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "delivery_address_id",
            "payment_method_id",
            "delivery_method_id",
            "status",
            "payment_status",
            "authorization_url",
            "payment_reference",
            "message",
            "date_created",
        ]

        read_only_fields = [
            "id",
            "order_number",
            "status",
            "payment_status",
            "authorization_url",
            "payment_reference",
            "date_created",
        ]


# class OrderItemListSerializer(serializers.ModelSerializer):
# model_name = serializers.CharField(source="content_type.model")
# item_create_review_url = serializers.SerializerMethodField()
# return_request_url = serializers.SerializerMethodField()
# item_details_url = serializers.SerializerMethodField()


# def get_item_create_review_url(self, obj):
#     from utils.orders.order import OrderItemSerializerUtils  # isort: skip
#     request = self.context.get("request")
#     return OrderItemSerializerUtils.get_item_create_review_url(request, obj)

# def get_return_request_url(self, obj):
#     from utils.orders.order import OrderItemSerializerUtils  # isort: skip
#     request = self.context.get("request")
#     return OrderItemSerializerUtils.get_return_request_url(request, obj)

# def get_item_details_url(self, obj):
#     from utils.orders.order import OrderItemSerializerUtils  # isort: skip
#     request = self.context.get("request")
#     return OrderItemSerializerUtils.get_item_details_url(request, obj)


class OrderItemListSerializer(serializers.ModelSerializer):
    model_name = serializers.CharField(source="content_type.model")
    item_create_review_url = serializers.SerializerMethodField()
    return_request_url = serializers.SerializerMethodField()
    item_details_url = serializers.SerializerMethodField()

    def get_item_create_review_url(self, obj):
        from utils.orders.order import OrderItemSerializerUtils  # isort: skip

        request = self.context.get("request")
        return OrderItemSerializerUtils.get_item_create_review_url(request, obj)

    def get_return_request_url(self, obj):
        from utils.orders.order import OrderItemSerializerUtils  # isort: skip

        request = self.context.get("request")
        return OrderItemSerializerUtils.get_return_request_url(request, obj)

    def get_item_details_url(self, obj):
        from utils.orders.order import OrderItemSerializerUtils  # isort: skip

        request = self.context.get("request")
        return OrderItemSerializerUtils.get_item_details_url(request, obj)

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "item_create_review_url",
            "return_request_url",
            "item_details_url",
            "image",
            "name",
            "model_name",
            "quantity",
            "unit_price",
            "sub_total",
            "total_amount",
        ]
        read_only_fields = ["id"]


class OrderItemSerializer(OrderItemListSerializer):
    class Meta(OrderItemListSerializer.Meta):
        model = OrderItem
        fields = OrderItemListSerializer.Meta.fields + [
            "sku",
            "unit_discount",
            "total_discount",
            "sub_total",
        ]
        read_only_fields = ["id"]


class OrderListSerializer(serializers.ModelSerializer):
    orderitems = OrderItemListSerializer(many=True, source="items")
    ordered_day = serializers.ReadOnlyField(source="get_ordered_day")
    delivered_day = serializers.ReadOnlyField(source="get_delivered_day")
    order_details_url = serializers.SerializerMethodField()
    order_status = serializers.ReadOnlyField(source="status")
    tracking_order_url = serializers.SerializerMethodField()

    def get_order_details_url(self, obj):
        request = self.context.get("request")
        order_number = obj.order_number if obj else None

        url = reverse(
            "order_details", kwargs={"order_number": order_number}, request=request
        )
        return url

    def get_tracking_order_url(self, obj):
        from utils.orders.order import OrderUtils  # isort: skip

        return OrderUtils.get_tracking_order_url(self, obj)

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "tracking_id",
            "ordered_day",
            "delivered_day",
            "delivery_status",
            "order_status",
            "order_details_url",
            "tracking_order_url",
            "orderitems",
        ]


class OrderDetailSerializer(serializers.ModelSerializer):
    orderitems = OrderItemSerializer(source="items", many=True)
    ordered_day = serializers.ReadOnlyField(source="get_ordered_day")
    delivered_day = serializers.ReadOnlyField(source="get_delivered_day")
    order_lists_url = serializers.SerializerMethodField()
    initialize_payment_url = serializers.SerializerMethodField()
    order_status = serializers.ReadOnlyField(source="status")
    tracking_order_url = serializers.SerializerMethodField()

    def get_order_lists_url(self, obj):

        request = self.context.get("request")
        url = reverse("order_list", request=request)
        return url

    def get_initialize_payment_url(self, obj):
        request = self.context.get("request")

        url = (
            reverse("initialize_payment", kwargs={"pk": obj.id}, request=request)
            if obj.status in [OrderStatus.CREATED, OrderStatus.FAILED]
            and obj.payments.exists()
            and obj.payments.first().status == PaymentStatus.FAILED
            else None
        )
        return url

    def get_tracking_order_url(self, obj):
        from utils.orders.order import OrderUtils  # isort: skip

        return OrderUtils.get_tracking_order_url(self, obj)

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "ordered_day",
            "delivered_day",
            "order_status",
            "delivery_status",
            "order_lists_url",
            "payment_status",
            "payment_reference",
            "tracking_order_url",
            "initialize_payment_url",
            "delivery_method_name",
            "payment_method_name",
            "tracking_id",
            "total_items",
            "sub_total_amount",
            "shipping_fee",
            "total_discount",
            "total_amount",
            "customer_note",
            "shipping_address_snapshot",
            "orderitems",
        ]


class TrackingOrderSerializer(serializers.ModelSerializer):
    timeline = serializers.SerializerMethodField()
    delivery_address = serializers.SerializerMethodField()

    def get_timeline(self, obj):
        from utils.orders.order import TrackingOrderSerializerUtils  # isort: skip

        return TrackingOrderSerializerUtils.get_timeline(obj)

    def get_delivery_address(self, obj):
        from utils.orders.order import OrderUtils  # sort : skip

        return OrderUtils.get_delivery_address(obj)

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "tracking_id",
            "status",
            "delivery_status",
            "estimated_delivery_day",
            "delivery_address",
            "timeline",
        ]
