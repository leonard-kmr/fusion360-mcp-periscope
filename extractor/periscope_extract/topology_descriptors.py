"""Describe live B-Rep surfaces and curves for the topology extractor.

These direct Fusion property reads are independent of selection and picking.
The bridge returns the descriptors alongside tokens consumed by measure.
Coordinates are XYZ in centimetres in the entity's existing frame.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from . import safe

if TYPE_CHECKING:
    from adsk.core import Arc3D, Circle3D, Cylinder, Line3D, Point3D, Vector3D
    from adsk.fusion import BRepEdge, BRepFace


def describe_geometry(
    entity: BRepEdge | BRepFace,
    collector: safe.Collector,
    *,
    geometry_filter: str | None = None,
) -> dict[str, Any]:
    """Return a type and descriptor, or an empty mapping for a filter miss.

    Apply the filter before sampling the surface. Geometry reads can be much
    more expensive than checking the type when most of a body is irrelevant.
    """
    warning_count = safe.mark(collector)
    geometry = safe.get(entity, "geometry", collector=collector)
    if geometry is None:
        if safe.mark(collector) == warning_count:
            collector.warn("topology.geometry", message="Fusion returned no geometry.")
        return {}
    geometry_type = safe.short_type(geometry)
    if geometry_filter is not None and geometry_type != geometry_filter:
        return {}

    try:
        descriptor = _analytic_properties(entity, geometry, geometry_type)
    except Exception as error:  # Fusion may invalidate a proxy between reads.
        collector.warn(f"{geometry_type}.geometry", error)
        descriptor = {"error": safe.exception_summary(error)}
    return {"geometry_type": geometry_type, "geometry": descriptor}


def _analytic_properties(
    entity: BRepEdge | BRepFace, geometry: Any, geometry_type: str
) -> dict[str, Any]:
    """Read the underlying geometry without changing its orientation."""
    if geometry_type == "Plane":
        # A Plane.origin may lie outside the trimmed face. pointOnFace is
        # inside the boundary. The outward face normal can be reversed with
        # respect to the underlying surface normal, so report both facts.
        return {
            "point_on_face_cm": _xyz(entity.pointOnFace),
            "normal": _xyz(geometry.normal),
            "is_param_reversed": entity.isParamReversed,
        }
    if geometry_type == "Cylinder":
        # An infinite axis origin alone cannot identify which side of a
        # part contains a trimmed bore. Also report a sample on the wall.
        return {
            "point_on_face_cm": _xyz(entity.pointOnFace),
            "axis_origin_cm": _xyz(geometry.origin),
            "axis": _xyz(geometry.axis),
            "radius_cm": _radius(geometry),
        }
    if geometry_type in ("Circle3D", "Arc3D"):
        circle = {
            "center_cm": _xyz(geometry.center),
            "radius_cm": _radius(geometry),
            "normal": _xyz(geometry.normal),
        }
        if geometry_type == "Arc3D":
            circle.update(_endpoints(geometry))
        return circle
    if geometry_type == "Line3D":
        return _endpoints(geometry)
    # Other curves and surfaces still supply usable identity and tokens.
    return {"analytic_descriptor_available": False}


def _xyz(point_or_vector: Point3D | Vector3D) -> list[float]:
    coordinates = [point_or_vector.x, point_or_vector.y, point_or_vector.z]
    if not all(math.isfinite(value) for value in coordinates):
        raise ValueError("Fusion did not provide three finite XYZ components.")
    return coordinates


def _radius(geometry: Cylinder | Circle3D | Arc3D) -> float:
    radius = geometry.radius
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError("Fusion did not provide a positive finite radius.")
    return radius


def _endpoints(curve: Arc3D | Line3D) -> dict[str, list[float]]:
    return {
        "start_point_cm": _xyz(curve.startPoint),
        "end_point_cm": _xyz(curve.endPoint),
    }
