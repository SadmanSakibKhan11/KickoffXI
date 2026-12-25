"""In-process dispatch for Firebase-native password reset emails."""

import logging
from queue import Empty, Full, Queue
from threading import Lock, Thread

from firebase_admin import auth, exceptions as fb_exceptions

from app.firebase_client import get_auth_module
from app.identity_rest import IdentityApiError, IdentityClient
from app.user_store import get_user_store

logger = logging.getLogger(__name__)


class PasswordResetWorker:
    """Run one job at a time, with a bounded number of waiting jobs per app."""

    def __init__(self, app, max_pending=32):
        self._app = app
        self._jobs = Queue(maxsize=max_pending)
        self._lock = Lock()
        self._running = False

    def enqueue(self, email: str, continue_url: str) -> bool:
        with self._lock:
            try:
                self._jobs.put_nowait((email, continue_url))
            except Full:
                return False

            if not self._running:
                try:
                    Thread(target=self._run, name='password-reset', daemon=True).start()
                except RuntimeError:
                    self._jobs.get_nowait()
                    self._jobs.task_done()
                    logger.error('Could not start the password reset worker.')
                    return False
                self._running = True
        return True

    def _run(self):
        while True:
            with self._lock:
                try:
                    email, continue_url = self._jobs.get_nowait()
                except Empty:
                    self._running = False
                    return

            try:
                with self._app.app_context():
                    self._send(email, continue_url)
            except IdentityApiError as error:
                logger.warning('Firebase password reset request failed (HTTP %s).', error.status_code)
            except Exception as error:
                logger.error('Password reset job failed (%s).', type(error).__name__)
            finally:
                self._jobs.task_done()

    @staticmethod
    def _send(email: str, continue_url: str):
        try:
            user = get_auth_module().get_user_by_email(email)
        except (auth.UserNotFoundError, fb_exceptions.NotFoundError):
            return

        allowed, _ = get_user_store().check_and_update_reset_throttle(user.uid, cooldown_seconds=60)
        if allowed:
            IdentityClient().send_password_reset_email(email, continue_url=continue_url)
