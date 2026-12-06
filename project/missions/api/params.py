"""Reading and range-checking query parameters, shared by every endpoint that takes numbers."""
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
from rest_framework.exceptions import ValidationError

# Described once here so the generated API docs show them on every spatial endpoint.
LNG = OpenApiParameter("lng", OpenApiTypes.FLOAT, required=True, description="Longitude, -180 to 180")
LAT = OpenApiParameter("lat", OpenApiTypes.FLOAT, required=True, description="Latitude, -90 to 90")


def float_param(request, name, *, required=True, default=None, minimum=None, maximum=None):
    """Parse a numeric query parameter, raising a 400 with a clear message."""
    raw = request.query_params.get(name)
    if raw in (None, ""):
        if required and default is None:
            raise ValidationError({name: "This query parameter is required."})
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValidationError({name: f"'{raw}' is not a number."})
    if value != value or value in (float("inf"), float("-inf")):   # nan and infinity parse as floats but are never valid
        raise ValidationError({name: f"'{raw}' is not a finite number."})
    if minimum is not None and value < minimum or maximum is not None and value > maximum:
        raise ValidationError({name: f"Must be between {minimum} and {maximum}."})
    return value


def lng_lat(request):
    """Read and range-check the ``lng`` and ``lat`` query parameters shared by the spatial endpoints."""
    return (
        float_param(request, "lng", minimum=-180, maximum=180),
        float_param(request, "lat", minimum=-90, maximum=90),
    )
