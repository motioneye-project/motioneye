from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any

__all__ = ('MjpegUrl', 'RtmpUrl', 'RtspUrl', 'RtspsUrl')


@dataclass
class StreamUrl:
    scheme: str
    port: str
    host: str = '127.0.0.1'
    path: str = ''
    username: None | str = None
    password: None | str = None

    _tpl = '%(scheme)s://%(host)s%(port)s%(path)s'

    def __str__(self):
        return self._tpl % {
            'scheme': self.scheme,
            'host': self.host,
            'port': (':' + str(self.port)) if self.port else '',
            'path': self.path,
            'username': self.username,
            'password': self.password,
        }

    @classmethod
    def _get_dict_field_val(cls, k: str, v: Any) -> Any:
        try:
            return v or getattr(cls, k)
        except AttributeError:
            return v

    @classmethod
    def from_dict(cls, d: dict):  # -> typing.Self in Python >= v3.11
        return cls(
            **{
                k: cls._get_dict_field_val(k, v)
                for k, v in d.items()
                if k in inspect.signature(cls).parameters
            }
        )


@dataclass
class RtmpUrl(StreamUrl):
    scheme: str = 'rtmp'
    port: str = '1935'


@dataclass
class RtspUrl(StreamUrl):
    scheme: str = 'rtsp'
    port: str = '554'


@dataclass
class RtspsUrl(StreamUrl):
    scheme: str = 'rtsps'
    port: str = '322'


@dataclass
class MjpegUrl(StreamUrl):
    scheme: str = 'http'
    port: str = ''  # none in the URL: the default of the scheme, 443 for https
