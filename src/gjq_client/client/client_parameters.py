"""
客户端连接参数模块 (client_parameters.py)
==========================================

管理客户端连接参数，包括：
    - 服务地址 (base_url)
    - API Key 存储
    - JWT access_token 的获取、缓存与自动刷新
    - Token 过期检测（基于服务端返回的 expireAtTime 绝对时间戳）

认证流程::

    1. 用户传入 api_key
    2. 调用 POST /user/api/tokens 获取 JWT apiToken + expireAtTime
    3. 缓存 token 和过期时间戳
    4. 每次使用前检查是否过期（提前 60 秒刷新）
    5. 过期则用 api_key 重新调用认证接口

使用示例::

    params = ClientParameters(
        api_key="api_key",
        base_url="auth_url"
    )
    params.authenticate()          # 首次获取 token
    token = params.access_token    # 获取当前有效的 token
    if params.token_expired():
        params.refresh_token()     # 自动刷新
"""

import time
import logging
import base64
from http import HTTPStatus
from typing import Any, Optional

import requests

from gjq_client.utils.exceptions import (
    AuthenticationError,
    ConfigurationError,
    APIError,
    NetworkError,
    format_error_body,
)

from .backend_url_config import (
    default_base_url,
    DEFAULT_PQ_GATEWAY_URL,
    DEFAULT_PQ_SERVER_FINGERPRINT,
)

__all__ = ["ClientParameters"]

logger = logging.getLogger(__name__)


# Token 提前刷新的缓冲时间（秒）
TOKEN_REFRESH_BUFFER = 60


class ClientParameters:
    """客户端连接参数管理器。

    负责管理 API Key、服务地址、JWT access_token 的生命周期，
    包括首次获取、过期检测和自动刷新。

    Attributes:
        access_token: 当前有效的 JWT access_token，未认证时为 None。

    Args:
        api_key: 用户的 API Key。
        base_url: 认证 API 基础地址覆盖，默认 None（使用内置地址）。
        backend_url: 后端查询 API 基础地址覆盖，默认 None（使用内置地址）。
        channel: 平台渠道名称。
        pq_server_fingerprint: PQC Gateway 证书指纹。未提供时使用内置
            DEFAULT_PQ_SERVER_FINGERPRINT（默认启用防中间人校验）；
            传空字符串 "" 显式跳过校验（仅限调试）。

    Raises:
        ConfigurationError: api_key 为空时抛出。
    """

    def __init__(
        self,
        api_key: str,
        channel: str = "gjq_cloud",
        base_url: Optional[str] = None,
        backend_url: Optional[str] = None,
        pqc: bool = False,
        pq_gateway_url: str = DEFAULT_PQ_GATEWAY_URL,
        pq_server_fingerprint: Optional[str] = None,
    ):
        if not api_key or not api_key.strip():
            raise ConfigurationError("api_key cannot be empty (api_key 不能为空)")

        self.channel: str = channel
        self._api_key: str = api_key.strip()

        self._base_override = base_url.rstrip("/") if base_url else None
        self._backend_override = backend_url.rstrip("/") if backend_url else None

        self.pqc: bool = pqc
        self.pq_gateway_url: str = pq_gateway_url
        # 未显式提供指纹时回填内置默认值，保证 PQC 通道默认开启中间人防护；
        # 传空字符串 "" 才是显式跳过校验（仅限调试）。
        self.pq_server_fingerprint: Optional[str] = (
            pq_server_fingerprint
            if pq_server_fingerprint is not None
            else DEFAULT_PQ_SERVER_FINGERPRINT
        )

        # JWT token 相关状态
        self.access_token: Optional[str] = None
        self._expire_at: Optional[float] = None       # token 过期时间（秒级时间戳）
        self._user_id: Optional[str] = None           # 用户 ID
        self._session: Any = None                     # PQC RetrySession 引用（refresh 时复用）

    # ==========================================================================
    # 公共方法
    # ==========================================================================

    def authenticate(self, session: Any = None) -> dict:
        """使用 api_key 调用认证接口获取 JWT access_token。

        调用 POST /user/api/tokens，成功后缓存 token 及过期时间。

        Args:
            session: 可选的 RetrySession。传入时走 PQC 加密通道，
                     未传时使用原生 requests。

        Returns:
            认证接口返回的 data 字典，包含 apiToken, userId, expireAtTime 等。

        Raises:
            AuthenticationError: api_key 无效或认证失败。
            NetworkError: 网络连接失败。
            APIError: API 返回业务错误。
        """
        base_url = self._base_override or default_base_url()
        path = "/user/api/tokens"
        logger.info("Authenticating (正在认证)... (POST %s)", path)

        if session is not None:
            self._session = session  # cache for refresh_token

        try:
            if session is not None:
                response = session.request(
                    "POST", path,
                    json={"accessToken": self._api_key},
                    headers={"Content-Type": "application/json"},
                )
            else:
                response = requests.post(
                    f"{base_url}{path}",
                    json={"accessToken": self._api_key},
                    headers={"Content-Type": "application/json"},
                    timeout=30,
                )
        except requests.ConnectionError as e:
            raise NetworkError(f"Failed to connect to authentication service (无法连接到认证服务): {e}") from e
        except requests.Timeout as e:
            raise NetworkError(f"Authentication request timeout (认证请求超时): {e}") from e

        body = self._parse_response(
            response,
            parsing_error_message="Authentication response parsing failed, non-JSON format (认证响应解析失败，非 JSON 格式)",
        )

        # 按业务状态码处理
        code = body.get("code")

        if code == 80006:
            raise AuthenticationError(
                "User access token not found, invalid API Key (用户 access token 未找到，API Key 无效)",
                status_code=response.status_code,
                response_body=body,
            )

        if code == 10002:
            detail = body.get("data", {})
            raise AuthenticationError(
                f"Parameter validation error (入参校验错误): {detail}",
                status_code=response.status_code,
                response_body=body,
            )

        if code != 200:
            raise AuthenticationError(
                body.get("message", "Authentication failed (认证失败)"),
                status_code=response.status_code,
                response_body=body,
            )

        # code == 200：认证成功
        data = body.get("data", {})

        # 缓存 token 信息
        self.access_token = data["apiToken"]
        # expireAtTime 是 13 位毫秒时间戳，转换为秒级时间戳
        expire_at_ms = data.get("expireAtTime", 0)
        self._expire_at = expire_at_ms / 1000.0 if expire_at_ms else None
        self._user_id = data.get("userId")

        logger.info(
            "Authentication successful (认证成功) (userId=%s, expireAt=%.0f)",
            self._user_id, self._expire_at or 0
        )
        return data

    def token_expired(self) -> bool:
        """判断 access_token 是否已过期（提前 60 秒刷新）。

        基于服务端返回的 expireAtTime 绝对时间戳判断。

        Returns:
            True 表示 token 已过期或即将过期，需要刷新。
        """
        if self.access_token is None:
            return True

        if self._expire_at is not None:
            return time.time() >= (self._expire_at - TOKEN_REFRESH_BUFFER)

        return True

    def refresh_token(self) -> dict:
        """使用 api_key 重新获取 access_token。"""
        logger.info("Token expired, refreshing... (Token 已过期，正在刷新...)")
        return self.authenticate(self._session)

    def ensure_token_valid(self) -> None:
        """确保 access_token 有效，过期则自动刷新。

        在每次 API 请求前调用此方法，保证 token 的有效性。

        Raises:
            AuthenticationError: 刷新失败时抛出。
        """
        if self.token_expired():
            self.refresh_token()

    @property
    def api_key(self) -> str:
        """返回脱敏后的 api_key（仅显示前 4 位 + 后 4 位）。

        用于日志输出，避免泄露完整 api_key。
        """
        if len(self._api_key) <= 8:
            return self._api_key[:2] + "***"
        return self._api_key[:4] + "***" + self._api_key[-4:]

    @property
    def connection_parameters(self) -> dict:
        """返回连接参数摘要（用于调试）。

        Returns:
            包含 base_url, api_key(脱敏), token 状态的字典。
        """
        return {
            "base_url": "<hidden>",
            "api_key": self.api_key,
            "channel": self.channel,
            "has_token": self.access_token is not None,
            "token_expired": self.token_expired(),
            "user_id": self._user_id,
            "expire_at": self._expire_at,
        }

    @staticmethod
    def _parse_response(
        response: requests.Response,
        parsing_error_message: str = "API response parsing failed, non-JSON format (API 响应解析失败，非 JSON 格式)",
    ) -> Any:
        """优先处理 HTTP 错误，非 JSON 错误响应不应被归类为解析失败。"""
        if response.status_code != 200:
            try:
                body = response.json()
            except ValueError:
                body = response.text
                try:
                    reason = HTTPStatus(response.status_code).phrase
                except ValueError:
                    reason = "HTTP request failed"
                if response.status_code == 500:
                    hint = "云平台内部错误，服务端未能正常处理请求。请稍后重试；若持续出现，请联系平台管理员"
                elif 500 <= response.status_code < 600:
                    hint = "云平台服务端错误，服务暂时不可用。请稍后重试；若持续出现，请联系平台管理员"
                else:
                    hint = "HTTP 请求失败，请检查请求参数、认证信息或接口地址"
                message = f"{reason} ({hint})"
                detail = " ".join(body.split())
                if detail:
                    excerpt = detail[:200] + ("..." if len(detail) > 200 else "")
                    message += f"; Response (响应内容): {excerpt}"
            else:
                message = format_error_body(body)
            raise APIError(
                message=message,
                status_code=response.status_code,
                response_body=body,
            )

        try:
            return response.json()
        except ValueError as exc:
            raise APIError(
                message=parsing_error_message,
                status_code=response.status_code,
            ) from exc


