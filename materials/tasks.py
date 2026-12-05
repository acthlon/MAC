from celery import shared_task

from materials.models import MaterialVariant
from utils.core.core import InventoryUtils


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def send_material_stock_alert_task(self, variant_id, alert_type, current_stock):
    try:
        variant = MaterialVariant.objects.select_related("material").get(id=variant_id)

        color_label = variant.get_color_display() or "Standard"
        InventoryUtils.send_inventory_alert_email(
            item_name=variant.material.name,
            category_label="Fabric / Material",
            variant_details=f"Color: {color_label}",
            sku=variant.sku,
            alert_type=alert_type,
            current_stock=current_stock,
            admin_path="materials/materialvariant",
            variant_id=variant_id,
        )

    except MaterialVariant.DoesNotExist:
        return

    except Exception as exc:
        raise self.retry(exc=exc)
