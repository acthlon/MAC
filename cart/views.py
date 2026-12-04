from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.reverse import reverse

from cart.models import Cart, CartItem
from cart.serializers import CartItemWriteSerializer, CartSerializer
from utils.cart.cart import CartUtils  # isort : skip


class CartView(generics.RetrieveAPIView):
    permission_classes = [
        AllowAny,
    ]
    serializer_class = CartSerializer

    def retrieve(self, request, *args, **kwargs):

        user = request.user
        guest_cart_id = request.COOKIES.get("guest_cart_id") or request.headers.get(
            "X-Guest-Cart-Id"
        )
        should_delete_guest_cookie = False
        # If authenticated user has a lingering guest cookie, so it means he has a guest cart so merge them first beore performing the request

        if user.is_authenticated and guest_cart_id:
            CartUtils.merge_guest_cart(user=user, session_key=guest_cart_id)
            should_delete_guest_cookie = True

        # 2. FIX: If a fresh guest cart was minted, stamp the cookie on the response!
        cart = self.get_object()

        if not cart:
            from utils.core.core import CatalogUtils  # isort : skip

            context = {"request": request}
            similar_items = CatalogUtils.get_similar_items(context)

            data = {
                "cart_code": "",
                "cart_summary": {
                    "total_item_quantity": 0,
                    "cart_total_actual_price": "0.00",
                    "cart_total_discount": "0.00",
                    "cart_total_discounted_price": "0.00",
                },
                "homepage_url": reverse("home", request=request),
                "cart_items": [],
                "other_similar_items": similar_items,
            }

            return Response(data, status=status.HTTP_200_OK)

        serializer = self.get_serializer(cart)
        response = Response(serializer.data, status=status.HTTP_200_OK)

        if should_delete_guest_cookie:
            response.delete_cookie(key="guest_cart_id", path="/", samesite="None")

        return response

    def get_object(self):

        request = self.request
        user = request.user

        if user.is_authenticated:
            cart, created = Cart.objects.prefetch_related("items").get_or_create(
                user=user
            )
            return cart

        guest_cart_id = request.COOKIES.get("guest_cart_id") or request.headers.get(
            "X-Guest-Cart-Id"
        )

        if guest_cart_id:
            cart = (
                Cart.objects.prefetch_related("items")
                .filter(session_key=guest_cart_id)
                .first()
            )
            return cart

        return None


class AddToCartView(generics.CreateAPIView):
    permission_classes = [
        AllowAny,
    ]
    serializer_class = CartItemWriteSerializer

    def create(self, request, *args, **kwargs):

        user = request.user
        guest_cart_id = request.COOKIES.get("guest_cart_id") or request.headers.get(
            "X-Guest-Cart-Id"
        )
        should_delete_guest_cookie = False

        from utils.cart.cart import CartUtils  # isort : skip

        if user.is_authenticated and guest_cart_id:
            CartUtils.merge_guest_cart(user=user, session_key=guest_cart_id)
            should_delete_guest_cookie = True

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart_item = serializer.save()

        session_key = cart_item.cart.session_key
        response_data = serializer.data

        if not request.user.is_authenticated and session_key:
            response_data["session_key"] = session_key

        headers = self.get_success_headers(serializer.data)
        response = Response(
            response_data, status=status.HTTP_201_CREATED, headers=headers
        )

        if not request.user.is_authenticated and session_key:
            response.set_cookie(
                key="guest_cart_id",
                value=session_key,
                max_age=30 * 24 * 60 * 60,  # Valid for 30 days
                httponly=True,  # Security: prevents malicious XSS scripts from stealing it
                samesite="None",  # CRITICAL: Required for cross-origin localhost -> Render
                secure=True,  # CRITICAL: SameSite=None requires Secure=True
                path="/",
            )

        elif should_delete_guest_cookie:
            # Wipe leftover guest cookie for logged-in users
            response.delete_cookie(
                key="guest_cart_id",
                path="/",
                samesite="None",
            )

        return response


class CartItemUpdateDeleteView(generics.UpdateAPIView, generics.DestroyAPIView):
    permission_classes = [
        AllowAny,
    ]
    serializer_class = CartItemWriteSerializer

    http_method_names = ["patch", "delete", "options"]

    def get_object(self):
        user = self.request.user
        pk = self.kwargs.get("pk")

        if user.is_authenticated:
            cart_item = get_object_or_404(CartItem, id=pk, cart__user=user)
            return cart_item

        guest_cart_id = self.request.COOKIES.get(
            "guest_cart_id"
        ) or self.request.headers.get("X-Guest-Cart-Id")

        if not guest_cart_id:
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("Guest session identifier missing.")

        cart_item = get_object_or_404(CartItem, id=pk, cart__session_key=guest_cart_id)
        return cart_item
