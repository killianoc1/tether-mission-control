from rest_framework_gis.pagination import GeoJsonPagination


class Pagination(GeoJsonPagination):
    """Pages of up to 100 features (client can ask for up to 500); output stays valid GeoJSON."""

    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 500
