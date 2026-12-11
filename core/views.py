from datetime import timedelta
from itertools import zip_longest

from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.choices import TYPE_MODEL_MAP, Status
from core.filters import CatalogItemFilter
from core.pagination import CatalogPagination
from core.serializers import (
    BaseCatalogCardSerializer,
    CategorySerializer,
    HomePageSerializer,
)
from materials.models import Materials
from products.models import Products
from review.models import Reviews

from .models import Banner, Category


class HomePageAPIView(APIView):
    permission_classes = [AllowAny]
    serializer_class = HomePageSerializer

    def get(self, request):
        from utils.core.core import CatalogUtils  # isort : skip

        banners = Banner.objects.filter(status=Status.ACTIVE).order_by("display_order")
        categories = (
            Category.objects.filter(status=Status.ACTIVE)
            .select_related("target_model")
            .order_by("display_order")
        )
        featured_items = CatalogUtils.get_featured_items()

        new_arrivals = CatalogUtils.get_new_arrivals()
        reviews = (
            Reviews.objects.filter(purchase_verified=True)
            .select_related("user")
            .only(
                "comment",
                "rating",
                "user",
                "user__profile_image",
                "user__first_name",
                "user__last_name",
            )[:8]
        )

        # Separate categories based on their target model
        product_categories = [
            c
            for c in categories
            if c.target_model and c.target_model.model == "products"
        ]

        material_categories = [
            c
            for c in categories
            if c.target_model and c.target_model.model == "materials"
        ]

        data = {
            "banners": banners,
            "categories": categories,
            "featured_items": featured_items,
            "reviews": reviews,
            "product_categories": product_categories,
            "material_categories": material_categories,
            "new_arrivals": new_arrivals,
        }

        serializer = self.serializer_class(data, context={"request": request})
        return Response(serializer.data)


class NewArrivalsAPIView(generics.GenericAPIView):
    permission_classes = [AllowAny]
    serializer_class = BaseCatalogCardSerializer
    pagination_class = CatalogPagination
    queryset = Products.objects.none()

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = CatalogItemFilter
    search_fields = ("name", "description")
    ordering_fields = ("price", "quality_category", "created_at")
    ordering = ("-created_at",)

    def get(self, request, *args, **kwargs):

        thirty_days_ago = timezone.now() - timedelta(days=30)
        item_type = request.GET.get("type", "all").strip().lower()
        if item_type not in TYPE_MODEL_MAP:
            raise ValidationError(
                {
                    "type": "Invalid type. Choose from: 'all', 'products', or 'materials'."
                }
            )
        active_models = TYPE_MODEL_MAP[item_type]

        products_list = []
        if "products" in active_models:
            product_qs = (
                Products.objects.filter(
                    status=Status.ACTIVE,
                    # created_at__gte =thirty_days_ago
                )
                .select_related("categories")
                .order_by("-created_at")
            )

            products_list = list(self.filter_queryset(product_qs)[:100])

        materials_list = []
        if "materials" in active_models:
            material_qs = (
                Materials.objects.filter(
                    status=Status.ACTIVE,
                    # created_at__gte =thirty_days_ago
                )
                .select_related("categories")
                .order_by("-created_at")
            )

            materials_list = list(self.filter_queryset(material_qs)[:100])

        interleaved = [
            item
            for pair in zip_longest(products_list, materials_list)
            for item in pair
            if item is not None
        ]

        categories_qs = (
            Category.objects.filter(
                status=Status.ACTIVE,
                target_model__model__in=active_models,
            )
            .select_related("target_model")
            .defer("image", "icon")
            .order_by("display_order")
        )

        def serialize_group(model_name):
            items = [
                c
                for c in categories_qs
                if c.target_model and c.target_model.model == model_name
            ]
            return (
                CategorySerializer(items, many=True, context={"request": request}).data
                if items
                else []
            )

        product_categories = serialize_group("products")
        material_categories = serialize_group("materials")

        page = self.paginate_queryset(interleaved)
        serializer = self.serializer_class(
            page if page is not None else interleaved,
            many=True,
            context={"request": request},
        )

        products_count = len(products_list)
        materials_count = len(materials_list)
        counts = {
            "all": products_count + materials_count,
            "products": products_count,
            "materials": materials_count,
        }

        if page is not None:
            response = self.get_paginated_response(serializer.data)
            results = response.data.pop("results")
            response.data = {
                **response.data,
                "counts": counts,
                "results": results,
                "product_categories": product_categories,
                "material_categories": material_categories,
            }
            return response

        return Response(
            {
                "counts": counts,
                "results": serializer.data,
                "product_categories": product_categories,
                "material_categories": material_categories,
            }
        )
