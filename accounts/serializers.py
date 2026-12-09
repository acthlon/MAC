import redis
from django.conf import settings
from django.contrib.auth import authenticate
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework import serializers
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import CustomUser
from accounts.utils.passwordvalidate import validate_password_strength
from core.choices import MAX_FILE_SIZE

redis_url = settings.BASE_REDIS_URL
redis_client = redis.from_url(f"{redis_url}/0", decode_responses=True)


class CustomUserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=9)
    confirm_password = serializers.CharField(write_only=True, min_length=9)
    username = serializers.CharField(read_only=True)

    def validate(self, data):

        request_method = self.context["request"].method

        if request_method == "POST":
            password = data.get("password")
            confirm_password = data.get("confirm_password")

            if password != confirm_password:
                raise ValidationError("The passwords must match")

            if password:
                if not validate_password_strength(password):
                    raise serializers.ValidationError(
                        "Password doesn't meet the requirements"
                    )
        return data

    def create(self, validated_data):
        validated_data.pop(
            "confirm_password", None
        )  # we removed confirm_password because we don't need it for creating the user we only needed to validate password
        # password = validated_data.pop("password")
        user = CustomUser.objects.create_user(**validated_data)
        # user.set_password(password)  i don't need this anymore, create_user function will create the user and hash the password automatically and save too
        # user.save()
        return user

    class Meta:
        model = CustomUser
        fields = (
            "password",
            "confirm_password",
            "email",
            "phone",
            "first_name",
            "last_name",
            "username",
            "gender",
        )


class ResendActivationSerializer(serializers.Serializer):
    email = serializers.EmailField(
        required=False,
        error_messages={"invalid": "Enter a valid email address."},
    )
    receipt = serializers.CharField(required=False, allow_blank=False)

    def validate(self, attrs):
        if not attrs.get("email") and not attrs.get("receipt"):
            raise serializers.ValidationError(
                "Provide either an email address or a verification receipt."
            )
        return attrs


class UserProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomUser

        fields = [
            "country",
            "state",
            "city",
            "address",
            "profile_image",
            "phone",
            "gender",
            "email",
            "first_name",
            "last_name",
        ]
        read_only_fields = ["gender", "email", "first_name", "last_name"]


class UpdateUserProfileSerializer(serializers.ModelSerializer):
    def validate(self, data):

        request = self.context["request"]
        request_method = request.method
        user = request.user

        if request_method == "PATCH":
            if "profile_image" in data:
                profile_image = data.get("profile_image")

                if profile_image and profile_image.size > MAX_FILE_SIZE:
                    raise serializers.ValidationError(
                        {"message": "Profile Image must not exceed 5MB"}
                    )
        return data

    class Meta:
        model = CustomUser
        fields = ["country", "state", "city", "address", "profile_image", "username"]


class UpdatePasswordSerializer(serializers.ModelSerializer):
    password = serializers.CharField(required=True)
    old_password = serializers.CharField(write_only=True, required=True)
    confirm_password = serializers.CharField(write_only=True, required=True)

    def validate(self, data):

        request = self.context.get("request")
        user = request.user

        password = data.get("password")
        confirm_password = data.get("confirm_password")
        old_password = data.get("old_password")

        if old_password and not user.check_password(old_password):
            raise serializers.ValidationError({"message": "Old password doesn't match"})

        if password != confirm_password:
            raise ValidationError("The passwords must match")

        if not validate_password_strength(password):
            raise serializers.ValidationError(
                {"message": "Password doesn't meet the requirements"}
            )
        return data

    def update(self, instance, validated_data):

        password = validated_data.get("password")
        instance.set_password(password)
        instance.save(update_fields=["password"])
        return instance

    class Meta:
        model = CustomUser
        fields = ["password", "old_password", "confirm_password"]


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(
        required=True,
    )
    access = serializers.CharField(
        required=False,
        allow_blank=True,
    )

    def validate(self, attrs):
        self.refresh_token = attrs.get("refresh")
        self.access_token = attrs.get("access")
        return attrs

    def save(self, **kwargs):

        try:
            token = RefreshToken(self.refresh_token)
            token.blacklist()
        except TokenError:
            pass

        if self.access_token:
            try:
                access = AccessToken(self.access_token)
                jti = access.get("jti")
                exp_timestamp = access.get("exp")
                if jti and exp_timestamp:
                    now_timestamp = int(timezone.now().timestamp())
                    ttl = exp_timestamp - now_timestamp
                    if ttl > 0:
                        redis_client.setex(f"blacklist:{jti}", ttl, "revoked")
            except TokenError:
                pass


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True)
    password = serializers.CharField(
        write_only=True, required=True, style={"input_type": "password"}
    )

    def validate(self, attrs):
        email = attrs.get("email").lower().strip()
        password = attrs.get("password")
        # Authenticate against Django's authentication backends
        request = self.context.get("request")
        user = authenticate(request=request, email=email, password=password)
        if not user:
            raise serializers.ValidationError(
                {
                    "detail": "Invalid credentials. Please verify your email and password."
                }
            )
        if not user.is_active:
            raise serializers.ValidationError(
                {"detail": "This account is inactive. Please verify your email first."}
            )
        # Attach the authenticated user to validated_data for the view
        attrs["user"] = user
        return attrs
