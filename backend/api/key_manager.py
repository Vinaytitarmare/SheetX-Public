import os
import time
import threading
import itertools
import logging
from typing import List
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

class KeyPool:
    def __init__(self, prefix: str, max_index: int, fallback_key_name: str, provider_name: str, cooldown_seconds: int = 60):
        self.provider_name = provider_name
        self.cooldown_seconds = cooldown_seconds
        
        self.keys = []
        for i in range(1, max_index + 1):
            key = os.environ.get(f"{prefix}_{i}")
            if key and key.strip():
                self.keys.append(key.strip())
                
        # Fallback to single key if numbered keys are not found
        if not self.keys:
            fallback = os.environ.get(fallback_key_name)
            if fallback and fallback.strip():
                self.keys.append(fallback.strip())
                
        if not self.keys:
            logger.warning(f"No API keys found for {provider_name} (checked {prefix}_1 to {max_index} and {fallback_key_name})")
        else:
            logger.info(f"Initialized {provider_name} KeyPool with {len(self.keys)} keys.")
            
        self._cycle = itertools.cycle(self.keys) if self.keys else None
        self._lock = threading.Lock()
        
        # Dict mapping key -> timestamp when it was rate limited
        self._rate_limited: dict[str, float] = {}

    def get_key(self) -> str:
        """Returns the next available key in a round-robin fashion."""
        if not self.keys:
            raise ValueError(f"No API keys configured for {self.provider_name}")
            
        with self._lock:
            self._cleanup_cooldowns()
            
            # If all keys are rate limited, we have to wait for the one that unlocks soonest
            if len(self._rate_limited) >= len(self.keys):
                oldest_key = min(self._rate_limited, key=self._rate_limited.get)
                wait_time = (self._rate_limited[oldest_key] + self.cooldown_seconds) - time.time()
                if wait_time > 0:
                    logger.warning(f"All {self.provider_name} keys rate limited. Waiting {wait_time:.1f}s")
                    time.sleep(wait_time)
                self._cleanup_cooldowns()

            # Cycle until we find a key not in the rate limited dict
            for _ in range(len(self.keys)):
                key = next(self._cycle)
                if key not in self._rate_limited:
                    return key
                    
            # Fallback if something weird happened (should be caught above)
            return self.keys[0]

    def mark_rate_limited(self, key: str):
        """Marks a key as rate limited, putting it in cooldown."""
        with self._lock:
            if key in self.keys:
                self._rate_limited[key] = time.time()
                logger.warning(f"Marked {self.provider_name} key ending in ...{key[-4:]} as rate limited.")

    def get_available_keys(self, n: int) -> List[str]:
        """Gets up to n distinct available keys. Useful for parallel execution."""
        if not self.keys:
            raise ValueError(f"No API keys configured for {self.provider_name}")
            
        with self._lock:
            self._cleanup_cooldowns()
            
            available = [k for k in self.keys if k not in self._rate_limited]
            
            # If we need more keys than we have available, some tasks will have to wait or share.
            # But we return all available distinct keys first, then wrap around if needed.
            # For strict '1 key per page', if available < n, we might reuse keys or just return what we have.
            # We'll return a list of length n, repeating keys if necessary, but prioritizing available ones.
            
            if not available:
                # All rate limited, wait for shortest
                oldest_key = min(self._rate_limited, key=self._rate_limited.get)
                wait_time = (self._rate_limited[oldest_key] + self.cooldown_seconds) - time.time()
                if wait_time > 0:
                    time.sleep(wait_time)
                self._cleanup_cooldowns()
                available = [k for k in self.keys if k not in self._rate_limited]
                if not available:
                    available = self.keys # Desperate fallback

            result = []
            cycle_avail = itertools.cycle(available)
            for _ in range(n):
                result.append(next(cycle_avail))
            return result

    def _cleanup_cooldowns(self):
        """Removes keys from the rate_limited dict if their cooldown has expired."""
        now = time.time()
        expired = [k for k, timestamp in self._rate_limited.items() if now - timestamp > self.cooldown_seconds]
        for k in expired:
            del self._rate_limited[k]
            logger.info(f"{self.provider_name} key ending in ...{k[-4:]} recovered from rate limit.")

# Initialize global singletons lazily or eagerly. 
# We'll do it eagerly here to be ready for imports.
gemini_pool = KeyPool(
    prefix="GEMINI_API_KEY", 
    max_index=20, 
    fallback_key_name="GEMINI_API_KEY", 
    provider_name="Gemini",
    cooldown_seconds=120  # Increased from 60 to 120 for better recovery during overload
)

# If no GEMINI_API_KEY_* keys were found, also try GOOGLE_API_KEY as legacy fallback
if not gemini_pool.keys:
    legacy_key = os.environ.get("GOOGLE_API_KEY")
    if legacy_key and legacy_key.strip():
        gemini_pool.keys.append(legacy_key.strip())
        gemini_pool._cycle = itertools.cycle(gemini_pool.keys)
        logger.info("Using legacy GOOGLE_API_KEY as Gemini fallback.")
