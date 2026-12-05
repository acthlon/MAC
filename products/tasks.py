from celery import shared_task

from products.models import ProductVariantSize
from utils.core.core import InventoryUtils


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def send_product_stock_alert_task(self, variant_id, alert_type, current_stock):
    try:
        # Traverse both ForeignKeys (ProductVariantSize -> ProductVariant -> Products) in 1 JOIN
        variant_size = ProductVariantSize.objects.select_related(
            "variant__product"
        ).get(id=variant_id)

        color_label = variant_size.variant.get_color_display() or "Standard"
        size_label = variant_size.get_size_display() or variant_size.size or "One Size"

        InventoryUtils.send_inventory_alert_email(
            item_name=variant_size.variant.product.name,
            category_label="Ready-Made Product",
            variant_details=f"Color: {color_label} | Size: {size_label}",
            sku=variant_size.sku,
            alert_type=alert_type,
            current_stock=current_stock,
            admin_path="products/productvariantsize",
            variant_id=variant_id,
        )

    except ProductVariantSize.DoesNotExist:
        return

    except Exception as exc:
        raise self.retry(exc=exc)
