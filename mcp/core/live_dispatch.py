"""Explicit field policy for sending to a registered real ROS gateway."""

from dataclasses import asdict, dataclass
import math
import re

from src.dispatch_journal import intent_digest

from .sealien_protocol import LocalOrigin, ProtocolValidationError


@dataclass(frozen=True)
class UnitRoute:
    unit_id: str
    host: str
    port: int
    namespace: str

    @property
    def identity(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"ws://{host}:{self.port}{self.namespace}#{self.unit_id}"


@dataclass(frozen=True)
class SiteCoordinates:
    frame_id: str
    origin: LocalOrigin
    max_distance_m: float
    max_depth_m: float

    def check_target(self, latitude, longitude, depth, field):
        if (not -90 <= latitude <= 90 or not -180 <= longitude <= 180
                or not 0 <= depth <= self.max_depth_m):
            raise ProtocolValidationError(f"{field} 坐标或深度超出现场范围")
        lat1, lat2 = map(math.radians, (self.origin.latitude, latitude))
        delta_lon = math.radians(longitude - self.origin.longitude)
        arc = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
        distance = 2 * 6_371_008.8 * math.asin(math.sqrt(min(1, arc)))
        if distance > self.max_distance_m:
            raise ProtocolValidationError(f"{field} 超出现场原点的允许作业半径")


@dataclass(frozen=True)
class SiteTelemetry:
    device_max_age_seconds: float
    environment_max_age_seconds: float
    environment_radius_m: float
    environment_depth_tolerance_m: float


@dataclass(frozen=True)
class LiveDispatchPolicy:
    routes: tuple[UnitRoute, ...]
    coordinates: SiteCoordinates
    telemetry: SiteTelemetry

    def route_for(self, host, port):
        return next((route for route in self.routes if (route.host, route.port) == (host, port)), None)

    @property
    def version(self):
        return intent_digest(asdict(self))


def _exact_mapping(value, fields, path):
    if not isinstance(value, dict) or value.keys() != set(fields.split()):
        raise ValueError(f"{path} 必须完整声明 {fields}")
    return value


def _number(raw, name, *, lower=0, upper=math.inf, positive=False):
    value = raw[name]
    if (type(value) not in (int, float) or not lower <= value <= upper
            or value == math.inf or (positive and value <= 0)):
        raise ValueError(f"live_dispatch.{name} 超出允许范围")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"live_dispatch.{name} 超出允许范围") from exc


def parse_live_dispatch(raw) -> LiveDispatchPolicy:
    policy = _exact_mapping(raw, "routes coordinates telemetry", "live_dispatch")
    routes = []
    units, endpoints = set(), set()
    if not isinstance(policy["routes"], list) or not policy["routes"]:
        raise ValueError("live_dispatch.routes 必须声明至少一个单机绑定")
    for entry in policy["routes"]:
        route = UnitRoute(**_exact_mapping(entry, "unit_id host port namespace", "live_dispatch.routes"))
        if (not isinstance(route.unit_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", route.unit_id)
                or not isinstance(route.host, str) or not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", route.host)
                or type(route.port) is not int or not 1 <= route.port <= 65535
                or not isinstance(route.namespace, str)
                or not re.fullmatch(r"(?:/[A-Za-z_][A-Za-z0-9_]*)*", route.namespace)):
            raise ValueError("live_dispatch.routes 单机、网关或 ROS 命名空间无效")
        endpoint = (route.host, route.port)
        if route.unit_id in units or endpoint in endpoints:
            raise ValueError("live_dispatch.routes 单机和当前协议的网关地址必须唯一")
        units.add(route.unit_id)
        endpoints.add(endpoint)
        routes.append(route)

    coord = _exact_mapping(policy["coordinates"],
                           "input_type frame_id depth_direction origin max_distance_m max_depth_m",
                           "live_dispatch.coordinates")
    if (coord["input_type"], coord["frame_id"], coord["depth_direction"]) != ("wgs84", "odom", "negative_z"):
        raise ValueError("现场协议要求明确声明 wgs84、odom 和 negative_z")
    origin = _exact_mapping(coord["origin"], "latitude longitude altitude", "live_dispatch.coordinates.origin")
    coordinates = SiteCoordinates(
        coord["frame_id"], LocalOrigin(_number(origin, "latitude", lower=-90, upper=90),
                                       _number(origin, "longitude", lower=-180, upper=180),
                                       _number(origin, "altitude", lower=-12000, upper=12000)),
        _number(coord, "max_distance_m", upper=100000, positive=True),
        _number(coord, "max_depth_m", upper=12000, positive=True),
    )
    limits = _exact_mapping(policy["telemetry"],
                            "device_max_age_seconds environment_max_age_seconds environment_radius_m environment_depth_tolerance_m",
                            "live_dispatch.telemetry")
    telemetry = SiteTelemetry(*(_number(limits, name, positive=True) for name in SiteTelemetry.__annotations__))
    return LiveDispatchPolicy(tuple(routes), coordinates, telemetry)
