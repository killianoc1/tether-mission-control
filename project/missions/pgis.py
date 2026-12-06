"""Native PostGIS functions as Django ORM expressions.

GeoDjango's built-in ``dwithin`` and ``Distance`` work in the field's own units, and for longitude/latitude data
that means degrees.  We want metres, which PostGIS gives us by casting ``geometry`` to ``geography``.  These few
small expressions let the ORM emit exactly that, so queries stay QuerySets instead of raw SQL strings, and the
SQL that reaches PostgreSQL is still ``ST_DWithin(col::geography, ...)`` - which the functional geography GiST
indexes (``scenario_base_geog_gist``, ``feature_geom_geog_gist``) can serve.
"""
from django.contrib.gis.db.models import GeometryField, PointField
from django.db.models import BooleanField, FloatField, Func, Value


def point(lng: float, lat: float) -> Value:
    """A WGS 84 point literal, passed to PostgreSQL as a bound parameter."""
    from django.contrib.gis.geos import Point
    return Value(Point(lng, lat, srid=4326), output_field=PointField(srid=4326))


class AsGeography(Func):
    """``expr::geography`` - measure on the spheroid in metres instead of in degrees."""
    template = "(%(expressions)s)::geography"
    output_field = GeometryField(srid=4326, geography=True)


class DWithinMetres(Func):
    """``ST_DWithin(a::geography, b::geography, metres)`` - index-assisted 'is within N metres'."""
    function = "ST_DWithin"
    output_field = BooleanField()

    def __init__(self, a, b, metres):
        super().__init__(AsGeography(a), AsGeography(b), metres)


class DistanceMetres(Func):
    """``ST_Distance(a::geography, b::geography, use_spheroid)`` in metres (spherical by default, like KNN)."""
    function = "ST_Distance"
    output_field = FloatField()

    def __init__(self, a, b, spheroid: bool = False):
        super().__init__(AsGeography(a), AsGeography(b), Value(spheroid))


class Covers(Func):
    """``ST_Covers(a, b)`` - true when ``a`` contains ``b`` including its boundary."""
    function = "ST_Covers"
    output_field = BooleanField()


class BearingDegrees(Func):
    """Compass bearing from ``a`` to ``b`` in degrees (0 = north, clockwise), measured on the spheroid.

    ``DEGREES(ST_Azimuth(a::geography, b::geography))``.  Django's own ``Azimuth`` works on the flat lon/lat
    plane, which is skewed at 53 degrees north; the geography version is the true direction.
    """
    template = "DEGREES(ST_Azimuth((%(expressions)s)))"
    arg_joiner = ")::geography, ("
    output_field = FloatField()


class KnnDistance(Func):
    """``a::geography <-> b::geography`` - the PostGIS nearest-neighbour operator, for ``order_by``.

    Unlike ``ST_Distance``, a GiST index on ``(col::geography)`` can serve ``ORDER BY col <-> point`` directly, so
    "nearest N" does not have to sort every row.  Use it to rank; use ``DistanceMetres`` to report the distance.
    """
    template = "%(expressions)s"
    arg_joiner = " <-> "
    output_field = FloatField()

    def __init__(self, a, b):
        super().__init__(AsGeography(a), AsGeography(b))
