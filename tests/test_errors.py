import unittest

from feature_coder.errors import (
    GitHubHardError,
    GitHubInfraError,
    GitHubVerificationError,
    InfraError,
    MissingGitHubTokenError,
    is_infra_error,
)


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


class TestGitHubErrors(unittest.TestCase):
    def test_hard_error_has_status_and_body_excerpt(self) -> None:
        error = GitHubHardError(
            "GitHub PATCH /repos/x failed with 422: refused",
            status_code=422,
            body_excerpt="refused",
        )

        self.assertEqual(error.status_code, 422)
        self.assertEqual(error.body_excerpt, "refused")
        self.assertEqual(error.status.value, 422)
        self.assertFalse(is_infra_error(error))

    def test_infra_error_has_status_and_body_excerpt(self) -> None:
        error = GitHubInfraError(
            "infra: GitHub GET /repos/x failed with 503: unavailable",
            status_code=503,
            body_excerpt="unavailable",
        )

        self.assertEqual(error.status_code, 503)
        self.assertEqual(error.body_excerpt, "unavailable")
        self.assertTrue(is_infra_error(error))

    def test_missing_token_message(self) -> None:
        self.assertEqual(str(MissingGitHubTokenError()), "GITHUB_TOKEN missing")

    def test_verification_error_is_hard(self) -> None:
        error = GitHubVerificationError("target SHA mismatch")
        self.assertEqual(str(error), "target SHA mismatch")
        self.assertFalse(is_infra_error(error))


if __name__ == "__main__":
    unittest.main()
