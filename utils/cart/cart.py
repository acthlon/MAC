from decimal import Decimal
from secrets import token_hex

from django.db import transaction
from django.db.models import Sum

from cart.models import Cart, CartItem


class CartUtils:
    @staticmethod
    def calculate_cart_total_item_count(cart):
        total = cart.items.aggregate(total_quantity=Sum("quantity"))["total_quantity"]
        return total or 0

    @staticmethod
    def cart_total_actual_price(cart):
        total_actual_price = 0
        for cartitem in cart.items.all():
            total_actual_price += (
                cartitem.content_object.calculate_variant_actual_unit_price
                * cartitem.quantity
                if cartitem.content_object
                else 0
            )

        return total_actual_price if total_actual_price else Decimal("0.00")

    @staticmethod
    def cart_total_discount(cart):

        # NOTE: Method 1
        total_discount = 0
        for cartitem in cart.items.all():
            sub_discount_total = (
                (cartitem.content_object.calculate_variant_discount * cartitem.quantity)
                if cartitem.content_object
                else 0
            )
            total_discount += sub_discount_total

        # # NOTE: method 2
        # total_discount = cart.items.content_object.aggregate(Sum("calculate_variant_discount" * ))[
        #     "discount__sum"
        # ]
        return total_discount if total_discount else Decimal("0.00")

    @staticmethod
    def cart_total_discounted_price(cart):

        total_discounted_price = 0
        for cartitem in cart.items.all():
            total_discounted_price += (
                (
                    cartitem.content_object.calculate_variant_discounted_price
                    * cartitem.quantity
                )
                if cartitem.content_object
                else 0
            )

        return total_discounted_price if total_discounted_price else Decimal("0.00")

    @staticmethod
    def generate_session_key():
        random_number = token_hex(16)
        return random_number

    @staticmethod
    @transaction.atomic
    def merge_guest_cart(user, session_key: str):

        if not session_key or not user:
            return

        guest_cart = (
            Cart.objects.filter(session_key=session_key)
            .prefetch_related("items")
            .first()
        )
        if not guest_cart:
            return

        user_cart, _ = Cart.objects.get_or_create(user=user)

        for guest_item in guest_cart.items.all():
            catalog_stock = getattr(guest_item.content_object, "stock", None)
            user_item = CartItem.objects.filter(
                cart=user_cart,
                content_type=guest_item.content_type,
                object_id=guest_item.object_id,
            ).first()

            if user_item:
                combined_quantity = user_item.quantity + guest_item.quantity

                if catalog_stock is not None and catalog_stock > 0:
                    user_item.quantity = min(combined_quantity, catalog_stock)

                else:
                    user_item.quantity = combined_quantity

                user_item.save(update_fields=["quantity"])
                guest_item.delete()

            else:
                if catalog_stock is not None and catalog_stock > 0:
                    if guest_item.quantity > catalog_stock:
                        guest_item.quantity = catalog_stock
                        guest_item.save(update_fields=["quantity"])

                guest_item.cart = user_cart
                guest_item.save(update_fields=["cart"])

        guest_cart.delete()


class CartItemUtils:
    @staticmethod
    def calculate_item_subtotal(cartitem):

        sub_total = Decimal("0.00")

        if cartitem.content_type and cartitem.content_object:
            item = cartitem.content_object
            quantity = Decimal(str(cartitem.quantity or 1))
            discounted_price = getattr(
                cartitem.content_object, "calculate_variant_discounted_price", 0
            )
            sub_total = Decimal(str(discounted_price)) * quantity

        return sub_total.quantize(Decimal("0.00"))

    # @staticmethod
    # def calculate_percent_discount(item):

    #     percent_discount = (item.discount / item.price) * 100
    #     return percent_discount.quantize(Decimal("0.00"))

    # @staticmethod
    # def calculate_discount(item):
    #     catalog_item = getattr(item,"product",None) or getattr(item,"material",None)
    #     return catalog_item.discount


# class CartViewUtils:

#     def
