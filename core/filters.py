import django_filters
from django.db.models import Avg

from core.choices import CATEGORY_CHOICES_BY_TYPE, Quality, Rating


class CatalogItemFilter(django_filters.FilterSet):
    name_search = django_filters.CharFilter(field_name="name", lookup_expr="icontains")
    description_search = django_filters.CharFilter(
        field_name="description", lookup_expr="icontains"
    )
    min_price = django_filters.NumberFilter(
        field_name="price", lookup_expr="gte", label="Min Price"
    )
    max_price = django_filters.NumberFilter(
        field_name="price", lookup_expr="lte", label="Max Price"
    )
    quality_category = django_filters.ChoiceFilter(
        choices=Quality.choices, lookup_expr="iexact", label="Quality"
    )

    category = django_filters.ChoiceFilter(
        field_name="categories__name",
        lookup_expr="iexact",
        choices=CATEGORY_CHOICES_BY_TYPE["all"],
        label="Category",
    )
    ratings = django_filters.ChoiceFilter(
        choices=Rating.choices,
        label="Rating",
        method="filter_by_average_rating",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Narrow dropdown choices dynamically when ?type=products or ?type=materials
        if self.request:
            item_type = self.request.GET.get("type", "all").strip().lower()
            if item_type in CATEGORY_CHOICES_BY_TYPE:
                self.filters["category"].extra["choices"] = CATEGORY_CHOICES_BY_TYPE[
                    item_type
                ]

    def filter_by_average_rating(self, queryset, name, value):
        if value:
            val = int(value)
            return queryset.annotate(avg_rating=Avg("reviews__rating")).filter(
                avg_rating__gte=val, avg_rating__lt=val + 1
            )
        return queryset
