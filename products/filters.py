from core.filters import CatalogItemFilter
from products.models import Products


class ProductFilter(CatalogItemFilter):
    class Meta:
        model = Products
        fields = ()
