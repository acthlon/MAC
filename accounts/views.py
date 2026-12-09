from functools import partial

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.signing import BadSignature, SignatureExpired
from django.db import transaction
from django.shortcuts import redirect
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import CustomUser
from accounts.serializers import (
    CustomUserSerializer,
    LoginSerializer,
    LogoutSerializer,
    ResendActivationSerializer,
    UpdatePasswordSerializer,
    UpdateUserProfileSerializer,
    UserProfileSerializer,
    redis_client,
)
from accounts.tasks import send_password_reset_email_task, send_registration_email_task
from accounts.tokens import (
    make_verify_email_receipt,
    verify_email_receipt,
    verify_email_verification_token,
)
from accounts.utils.passwordvalidate import validate_password_strength


class RegistrationView(APIView):
    permission_classes = [
        AllowAny,
    ]

    def post(self, request):

        serializer = CustomUserSerializer(
            data=request.data, context={"request": request}
        )

        serializer.is_valid(raise_exception=True)
        user = serializer.save()

        transaction.on_commit(partial(send_registration_email_task.delay, user.id))

        return Response(
            {
                "message": "registration was successful, check your e-mail for verification"
            },
            status=status.HTTP_201_CREATED,
        )


class VerifyEmailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, user_id, verification_token):
        frontend_url = settings.FRONTEND_URL.rstrip("/")

        try:
            uid, token_email = verify_email_verification_token(verification_token)
        except (BadSignature, SignatureExpired, KeyError):
            uid, token_email = None, None

        user = CustomUser.objects.filter(pk=user_id).first()

        if not user or uid != str(user.id) or token_email != user.email:
            url = f"{frontend_url}/verify-email?status=invalid_or_expired"
            if user and not user.is_active:
                receipt = make_verify_email_receipt(user.id)
                url += f"&receipt={receipt}"
            return redirect(url)

        if user.is_active:
            return redirect(f"{frontend_url}/verify-email?status=already_verified")

        user.is_active = True
        user.save(update_fields=["is_active"])
        return redirect(f"{frontend_url}/verify-email?status=success")


class ResendActivationView(generics.GenericAPIView):
    permission_classes = [AllowAny]
    serializer_class = ResendActivationSerializer

    def post(self, request, *args, **kwargs):

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = None
        receipt = serializer.validated_data.get("receipt")
        email = serializer.validated_data.get("email")

        if receipt:
            try:
                data = verify_email_receipt(receipt)
                uid = data.get("uid")
                if uid:
                    user = CustomUser.objects.filter(pk=uid).first()
            except (BadSignature, SignatureExpired, KeyError):
                if not email:
                    return Response(
                        {
                            "code": "receipt_expired",
                            "detail": (
                                "Your verification session expired. "
                                "Please enter your email address to resend."
                            ),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

        if user is None and email:
            user = CustomUser.objects.filter(
                email__iexact=email.lower().strip()
            ).first()

        if user and not user.is_active:
            cooldown_key = f"resend_activation_cooldown:{user.id}"
            if redis_client.set(cooldown_key, "1", ex=60, nx=True):
                transaction.on_commit(
                    partial(send_registration_email_task.delay, user.id)
                )

        return Response(
            {
                "detail": (
                    "If an unactivated account exists with this email, "
                    "a verification link has been sent."
                )
            },
            status=status.HTTP_200_OK,
        )


class PasswordResetRequestView(APIView):
    permission_classes = [
        AllowAny,
    ]

    def post(self, request):

        email = (request.data.get("email") or "").strip().lower()

        if not email:
            return Response(
                {"message": "Email address is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = CustomUser.objects.filter(email__iexact=email).first()

        resend_email = request.query_params.get("resend_email", None)

        if user:
            cooldown_key = f"password_reset_cooldown:{user.id}"

            if redis_client.set(cooldown_key, "1", ex=60, nx=True):
                transaction.on_commit(
                    partial(send_password_reset_email_task.delay, user.id, user.email)
                )

            return Response(
                {"message": "password reset link has been sent to your email"},
                status=status.HTTP_200_OK,
            )

        return Response(
            {"message": ("A password reset link has been sent to your email.")},
            status=status.HTTP_200_OK,
        )

    def get(self, request):

        resend_email = request.query_params.get("resend_email", None)

        try:
            user = CustomUser.objects.get(email=resend_email)
            if resend_email == user.email:
                transaction.on_commit(
                    partial(send_password_reset_email_task.delay, user.id, resend_email)
                )

                return Response(
                    {"message": "a new reset link has been sent to your e-mail"},
                    status=status.HTTP_200_OK,
                )

        except CustomUser.DoesNotExist:
            return Response(
                {"message": "User with this email does not exist."},
                status=status.HTTP_404_NOT_FOUND,
            )


class PasswordResetConfirmView(APIView):
    permission_classes = [
        AllowAny,
    ]

    def post(self, request, user_id, password_reset_token):

        user = CustomUser.objects.filter(pk=user_id).first()

        if not user or not default_token_generator.check_token(
            user, password_reset_token
        ):
            return Response(
                {"message": "invalid token or token expired, request for a new token"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_password = request.data.get("password")
        confirm_password = request.data.get("confirm_password")

        if not new_password or not confirm_password:
            return Response(
                {"message": "Both password fields are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if new_password != confirm_password:
            return Response(
                {"message": "Ensure both password fields are the same"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_password_strength(new_password)
        except ValidationError as e:
            return Response(
                {"message": e.messages[0]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save()
        return Response(
            {"message": "password set successfully"},
            status=status.HTTP_200_OK,
        )


class LoginView(generics.GenericAPIView):
    permission_classes = [AllowAny]
    serializer_class = LoginSerializer

    def post(self, request, *args, **kwargs):

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.validated_data["user"]
        login(request, user)

        token = RefreshToken.for_user(user)

        response_data = {
            "access_token": str(token.access_token),
            "refresh_token": str(token),
        }

        response = Response(response_data, status=status.HTTP_200_OK)

        guest_cart_id = request.COOKIES.get("guest_cart_id") or request.headers.get(
            "X-Guest-Cart-Id"
        )

        if guest_cart_id:
            from utils.cart.cart import CartUtils  # isort: skip

            CartUtils.merge_guest_cart(user=user, session_key=guest_cart_id)
            response.delete_cookie(key="guest_cart_id", path="/", samesite="None")

        return response


class RefreshTokenView(APIView):
    permission_classes = [
        AllowAny,
    ]

    def post(self, request):
        refresh_token = request.data.get("refresh_token")

        try:
            if not refresh_token:
                return Response(
                    {"message": "Refresh token is required"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            else:
                refresh = RefreshToken(refresh_token)
                access_token = str(refresh.access_token)

                return Response(
                    {"access_token": access_token}, status=status.HTTP_200_OK
                )

        except TokenError as e:
            return Response({"message": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class LogoutAPIView(generics.GenericAPIView):
    serializer_class = LogoutSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response(
            {"detail": "Session terminated. Both tokens successfully revoked."},
            status=status.HTTP_200_OK,
        )


class UserProfileView(generics.RetrieveUpdateAPIView):
    permission_classes = [
        IsAuthenticated,
    ]
    http_method_names = ["get", "patch", "options"]

    def get_object(self):

        user = self.request.user
        return user

    def get_serializer_class(self):

        if self.request.method in ["PUT", "PATCH"]:
            return UpdateUserProfileSerializer
        return UserProfileSerializer


class UpdatePasswordView(generics.UpdateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = UpdatePasswordSerializer
    http_method_names = ["patch", "options"]

    def get_object(self):
        user = self.request.user
        return user

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(
            {"message": "Password updated successfully"},
            status=status.HTTP_200_OK,
        )
