import unittest

from feature_coder.errors import InfraError, is_infra_error


class TestInfraErrors(unittest.TestCase):
    def test_typed_infra_error(self) -> None:
        self.assertTrue(is_infra_error(InfraError("infra: sandbox unavailable")))

    def test_github_5xx_is_infra(self) -> None:
        self.assertTrue(is_infra_error(RuntimeError("GitHub 503: unavailable")))

    def test_sandbox_proxy_is_infra(self) -> None:
        self.assertTrue(is_infra_error(RuntimeError("SandboxProxyInitialSetupError: Koyeb 500")))

    def test_github_4xx_is_not_infra(self) -> None:
        self.assertFalse(is_infra_error(RuntimeError("GitHub 422: invalid")))

    def test_wrapped_infra_error(self) -> None:
        try:
            try:
                raise InfraError("infra: sandbox 500")
            except InfraError as error:
                raise RuntimeError("activity failed") from error
        except RuntimeError as error:
            self.assertTrue(is_infra_error(error))


if __name__ == "__main__":
    unittest.main()
