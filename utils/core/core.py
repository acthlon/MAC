from functools import partial
from itertools import zip_longest

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.utils.html import strip_tags

from core.choices import Status
from core.serializers import BaseCatalogCardSerializer
from materials.models import Materials
from products.models import Products


class CategoryUtils:
    @staticmethod
    def get_all_material_categories(view):
        from core.models import Category  # isort: skip
        from core.serializers import CategorySerializer  # isort: skip

        context = view.get_serializer_context()
        queryset = Category.objects.filter(
            status=Status.ACTIVE, target_model__model="materials"
        )
        queryset_serialized = CategorySerializer(
            queryset, context=context, many=True
        ).data
        return queryset_serialized

    @staticmethod
    def get_all_product_categories(view):
        from core.models import Category  # isort: skip
        from core.serializers import CategorySerializer  # isort: skip

        context = view.get_serializer_context()
        queryset = Category.objects.filter(
            status=Status.ACTIVE, target_model__model="products"
        )
        queryset_serialized = CategorySerializer(
            queryset, context=context, many=True
        ).data
        return queryset_serialized


class CatalogUtils:
    @staticmethod
    def get_catalog_item(item_obj):
        variant_obj = getattr(item_obj, "content_object", None)
        if not variant_obj:
            return None

        # ProductVariantSize -> variant.product
        if hasattr(variant_obj, "variant") and hasattr(variant_obj.variant, "product"):
            return variant_obj.variant.product

        # ProductVariant -> product, or MaterialVariant -> material
        if hasattr(variant_obj, "product"):
            return variant_obj.product
        if hasattr(variant_obj, "material"):
            return variant_obj.material

        # If it's directly Products or Materials
        if hasattr(variant_obj, "name"):
            return variant_obj

        return None

    @staticmethod
    def get_new_arrivals(limit: int = 10):
        half = limit // 2

        product_new_arrivals = list(
            Products.objects.filter(status=Status.ACTIVE)
            .select_related("categories")
            .order_by("-created_at")[:limit]
        )
        material_new_arrivals = list(
            Materials.objects.filter(status=Status.ACTIVE)
            .select_related("categories")
            .order_by("-created_at")[:limit]
        )

        product_items = product_new_arrivals[:half]
        material_items = material_new_arrivals[:half]

        # If one category has fewer than 4 items, backfill from the other
        if len(product_items) < half:
            needed = half - len(product_items)
            material_items.extend(material_new_arrivals[half : half + needed])
        elif len(material_items) < half:
            needed = half - len(material_items)
            product_items.extend(product_new_arrivals[half : half + needed])

        interleaved = []
        for product, material in zip_longest(product_items, material_items):
            if product:
                interleaved.append(product)
            if material:
                interleaved.append(material)

        return interleaved[:limit]

    @staticmethod
    def get_featured_items(limit: int = 10):
        half = limit // 2

        featured_products = list(
            Products.objects.filter(status=Status.ACTIVE, discount__gt=15000)
            .select_related("categories")
            .order_by("-created_at")[:limit]
        )
        featured_materials = list(
            Materials.objects.filter(status=Status.ACTIVE, discount__gt=15000)
            .select_related("categories")
            .order_by("-created_at")[:limit]
        )

        product_items = featured_products[:half]
        material_items = featured_materials[:half]

        # If one category has fewer than 4 items, backfill from the other
        if len(product_items) < half:
            needed = half - len(product_items)
            material_items.extend(featured_materials[half : half + needed])
        elif len(material_items) < half:
            needed = half - len(material_items)
            product_items.extend(featured_products[half : half + needed])

        interleaved = []
        for product, material in zip_longest(product_items, material_items):
            if product:
                interleaved.append(product)
            if material:
                interleaved.append(material)

        return interleaved[:limit]

    @staticmethod
    def get_similar_items(context):

        products = Products.objects.filter(status=Status.ACTIVE)[:4]
        materials = Materials.objects.filter(status=Status.ACTIVE)[:4]

        combined = list(products) + list(materials)
        combined_serialized = BaseCatalogCardSerializer(
            combined, context=context, many=True
        ).data

        return combined_serialized


LOW_STOCK_THRESHOLD = 10


class InventoryUtils:
    @staticmethod
    def deduct_order_stock(order, *, allow_shortage: bool = False) -> bool:

        stock_shortage = False
        stock_errors = []

        with transaction.atomic():
            # Sort by (content_type_id, object_id) so concurrent orders always
            # lock rows in the same order and never deadlock.

            ordered_items = (
                order.items.select_related("content_type")
                .order_by("content_type_id", "object_id")
                .all()
            )

            for order_item in ordered_items:
                model_class = order_item.content_type.model_class()
                locked_item = model_class.objects.select_for_update().get(
                    pk=order_item.object_id
                )

                if not hasattr(locked_item, "stock"):
                    continue

                if locked_item.stock >= order_item.quantity:
                    locked_item.stock -= order_item.quantity
                elif allow_shortage:
                    # Online payment already succeeded; clamp to 0 and flag shortage
                    stock_shortage = True
                    locked_item.stock = 0
                else:
                    # COD checkout: reject before confirming the order
                    stock_errors.append(
                        f"'{order_item.name}' only has {locked_item.stock} left in stock but added {order_item.quantity} to cart"
                    )
                    continue

                locked_item.save(update_fields=["stock"])

            if stock_errors:
                raise ValueError(" ".join(stock_errors))

        return stock_shortage

    @staticmethod
    def dispatch_stock_threshold_alert(instance, created, alert_task):
        old_stock = getattr(instance, "_original_stock", None)
        new_stock = instance.stock
        instance._original_stock = (
            new_stock  # Prevent double-firing on second save in same request
        )

        if created or old_stock is None or old_stock == new_stock:
            return

        if old_stock > 0 and new_stock <= 0:
            alert_type = "OUT_OF_STOCK"
        elif old_stock > LOW_STOCK_THRESHOLD and 0 < new_stock <= LOW_STOCK_THRESHOLD:
            alert_type = "LOW_STOCK"
        else:
            return

        transaction.on_commit(
            partial(alert_task.delay, instance.id, alert_type, new_stock)
        )

    @staticmethod
    def send_inventory_alert_email(
        *,
        item_name: str,
        category_label: str,
        variant_details: str,
        sku: str | None,
        alert_type: str,
        current_stock: int,
        admin_path: str,
        variant_id: str,
    ):
        from accounts.models import CustomUser  # isort : skip

        if alert_type == "OUT_OF_STOCK":
            subject = f"🚨 Marvelam Out of Stock: {item_name} ({variant_details})"
        else:
            subject = f"⚠️ Marvelam Low Stock ({current_stock} left): {item_name} ({variant_details})"

        site_url = getattr(settings, "SITE_URL", "").rstrip("/")
        admin_prefix = getattr(settings, "ADMIN_URL", "backoffice/").lstrip("/")
        admin_url = f"{site_url}/{admin_prefix}{admin_path}/{variant_id}/change/"

        context = {
            "item_name": item_name,
            "category_label": category_label,  # "Material Variant" or "Product Variant Size"
            "variant_details": variant_details,  # e.g., "Color: Black, Size: M"
            "sku": sku or "N/A",
            "alert_type": alert_type,
            "current_stock": current_stock,
            "site_url": site_url,
            "admin_url": admin_url,
        }

        html_message = render_to_string(
            "email/admin/inventory-stock-alert.html",
            context=context,
        )
        plain_message = strip_tags(html_message)

        staff_emails = list(
            CustomUser.objects.filter(is_staff=True, is_active=True)
            .exclude(email__isnull=True)
            .exclude(email="")
            .values_list("email", flat=True)
        )

        recipient_list = (
            staff_emails
            if staff_emails
            else [admin[1] for admin in getattr(settings, "ADMINS", [])]
            or [settings.DEFAULT_FROM_EMAIL]
        )

        for email in recipient_list:
            send_mail(
                subject=subject,
                message=plain_message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[email],
                html_message=html_message,
                fail_silently=False,
            )
