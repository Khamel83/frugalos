"""
Hermes Configuration Management
Handles environment variables and configuration settings
"""

import os
import json
import yaml
from typing import Dict, Any, Optional


def _uhp_headers_from_environment() -> Optional[Dict[str, str]]:
    """Parse optional UHP request headers supplied as a JSON object."""
    raw_headers = (
        os.getenv("HERMES_UHP_HEADERS")
        or os.getenv("HERMES_HARNESSROUTER_HEADERS")
        or os.getenv("HARNESSROUTER_HEADERS")
    )
    if not raw_headers:
        return None

    headers = json.loads(raw_headers)
    if not isinstance(headers, dict):
        raise ValueError("UHP headers must be configured as a JSON object")
    return {str(key): str(value) for key, value in headers.items()}

class Config:
    """Configuration manager for Hermes application"""

    def __init__(self, config_file: Optional[str] = None):
        self.config_file = config_file or os.getenv('HERMES_CONFIG_FILE', 'hermes/config.yaml')
        self._config = {}
        self.load_config()

    def load_config(self):
        """Load configuration from file and environment"""
        # Load from YAML file if it exists
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r') as f:
                    self._config = yaml.safe_load(f) or {}
            except Exception as e:
                print(f"Warning: Could not load config file {self.config_file}: {e}")
                self._config = {}

        # Override with environment variables
        env_overrides = {
            'hermes.debug': os.getenv('HERMES_DEBUG', 'false').lower() == 'true',
            'hermes.host': os.getenv('HERMES_HOST', '0.0.0.0'),
            'hermes.port': int(os.getenv('HERMES_PORT', '5000')),
            'hermes.secret_key': os.getenv('HERMES_SECRET_KEY'),
            'database.path': os.getenv('HERMES_DB_PATH', 'hermes.db'),
            'tailscale.api_key': os.getenv('TAILSCALE_API_KEY'),
            'tailscale.network': os.getenv('TAILSCALE_NETWORK'),
            'talos.endpoint': os.getenv('TALOS_ENDPOINT'),
            'hermes.allow_remote': os.getenv('HERMES_ALLOW_REMOTE', '0') == '1',
            'hermes.timeout': int(os.getenv('HERMES_TIMEOUT', '300')),
            'metalearning.enabled': os.getenv('HERMES_METALEARNING_ENABLED', 'true').lower() == 'true',
            'metalearning.max_questions': int(os.getenv('HERMES_METALEARNING_MAX_QUESTIONS', '3')),
            'uhp.base_url': (
                os.getenv('HERMES_UHP_BASE_URL')
                or os.getenv('HERMES_HARNESSROUTER_BASE_URL')
                or os.getenv('HARNESSROUTER_BASE_URL')
            ),
            'uhp.auth_token': (
                os.getenv('HERMES_UHP_AUTH_TOKEN')
                or os.getenv('HERMES_HARNESSROUTER_AUTH_TOKEN')
                or os.getenv('HERMES_HARNESSROUTER_API_KEY')
                or os.getenv('HARNESSROUTER_AUTH_TOKEN')
                or os.getenv('HARNESSROUTER_API_KEY')
            ),
            'uhp.connect_timeout': (
                float(
                    os.getenv('HERMES_UHP_CONNECT_TIMEOUT')
                    or os.getenv('HERMES_HARNESSROUTER_CONNECT_TIMEOUT')
                    or os.getenv('HARNESSROUTER_CONNECT_TIMEOUT')
                )
                if (
                    os.getenv('HERMES_UHP_CONNECT_TIMEOUT')
                    or os.getenv('HERMES_HARNESSROUTER_CONNECT_TIMEOUT')
                    or os.getenv('HARNESSROUTER_CONNECT_TIMEOUT')
                )
                else None
            ),
            'uhp.read_timeout': (
                float(
                    os.getenv('HERMES_UHP_READ_TIMEOUT')
                    or os.getenv('HERMES_HARNESSROUTER_READ_TIMEOUT')
                    or os.getenv('HARNESSROUTER_READ_TIMEOUT')
                )
                if (
                    os.getenv('HERMES_UHP_READ_TIMEOUT')
                    or os.getenv('HERMES_HARNESSROUTER_READ_TIMEOUT')
                    or os.getenv('HARNESSROUTER_READ_TIMEOUT')
                )
                else None
            ),
            'uhp.headers': _uhp_headers_from_environment(),
        }

        for key, value in env_overrides.items():
            if value is not None:
                self.set(key, value)

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value by key (supports dot notation)"""
        keys = key.split('.')
        value = self._config

        try:
            for k in keys:
                value = value[k]
            return value
        except (KeyError, TypeError):
            return default

    def set(self, key: str, value: Any):
        """Set configuration value by key (supports dot notation)"""
        keys = key.split('.')
        config = self._config

        for k in keys[:-1]:
            if k not in config:
                config[k] = {}
            config = config[k]

        config[keys[-1]] = value

    def get_database_config(self) -> Dict[str, Any]:
        """Get database configuration"""
        return {
            'path': self.get('database.path', 'hermes.db'),
            'timeout': self.get('database.timeout', 30),
            'check_same_thread': False
        }

    def get_tailscale_config(self) -> Dict[str, Any]:
        """Get Tailscale configuration"""
        return {
            'api_key': self.get('tailscale.api_key'),
            'network': self.get('tailscale.network'),
            'timeout': self.get('tailscale.timeout', 30)
        }

    def get_hermes_config(self) -> Dict[str, Any]:
        """Get Hermes configuration"""
        return {
            'allow_remote': self.get('hermes.allow_remote', False),
            'timeout': self.get('hermes.timeout', 300),
            'working_dir': self.get('hermes.working_dir', 'out'),
            'models': {
                'text': self.get('hermes.models.text', 'llama3.1:8b-instruct'),
                'code': self.get('hermes.models.code', 'qwen2.5-coder:7b')
            }
        }

    def get_local_execution_config(self) -> Dict[str, Any]:
        """Get local execution configuration"""
        return {
            'allow_remote': self.get('hermes.allow_remote', False),
            'timeout': self.get('hermes.timeout', 300),
            'working_dir': self.get('hermes.working_dir', 'out'),
            'models': {
                'text': self.get('hermes.models.text', 'llama3.1:8b-instruct'),
                'code': self.get('hermes.models.code', 'qwen2.5-coder:7b')
            }
        }
    def get_uhp_config(self) -> Dict[str, Any]:
        """Get HarnessRouter UHP client configuration."""
        backend_config = self.get('backends.harnessrouter', {}) or {}
        legacy_config = self.get('harnessrouter', {}) or {}
        configured_headers = (
            self.get('uhp.headers')
            or backend_config.get('headers')
            or legacy_config.get('headers')
            or {}
        )
        return {
            'base_url': (
                self.get('uhp.base_url')
                or backend_config.get('base_url')
                or legacy_config.get('base_url')
                or 'http://localhost:3000'
            ),
            'auth_token': (
                self.get('uhp.auth_token')
                or backend_config.get('auth_token')
                or legacy_config.get('auth_token')
            ),
            'connect_timeout': (
                self.get('uhp.connect_timeout')
                if self.get('uhp.connect_timeout') is not None
                else backend_config.get('connect_timeout', legacy_config.get('connect_timeout', 5.0))
            ),
            'read_timeout': (
                self.get('uhp.read_timeout')
                if self.get('uhp.read_timeout') is not None
                else backend_config.get('read_timeout', legacy_config.get('read_timeout', 300.0))
            ),
            'headers': dict(configured_headers),
        }


    def get_metalearning_config(self) -> Dict[str, Any]:
        """Get meta-learning configuration"""
        return {
            'enabled': self.get('metalearning.enabled', True),
            'max_questions': self.get('metalearning.max_questions', 3),
            'min_confidence': self.get('metalearning.min_confidence', 0.7),
            'learning_rate': self.get('metalearning.learning_rate', 0.1)
        }

    def get_backend_config(self, backend_name: str) -> Dict[str, Any]:
        """Get configuration for a specific backend"""
        return self.get(f'backends.{backend_name}', {})

    def is_debug_mode(self) -> bool:
        """Check if debug mode is enabled"""
        return self.get('hermes.debug', False)

    def __getitem__(self, key: str) -> Any:
        """Dictionary-style access"""
        return self.get(key)

    def __setitem__(self, key: str, value: Any):
        """Dictionary-style assignment"""
        self.set(key, value)

    def to_dict(self) -> Dict[str, Any]:
        """Return complete configuration as dictionary"""
        return self._config.copy()