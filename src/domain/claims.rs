use super::user::{Email, UserId};

/// JWT claims for an authenticated session. Times are Unix epoch seconds.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Claims {
    /// Subject: the user id.
    pub sub: UserId,
    pub email: Email,
    /// Issued at.
    pub iat: i64,
    /// Expiry.
    pub exp: i64,
}

impl Claims {
    pub fn new(sub: UserId, email: Email, iat: i64, ttl_secs: i64) -> Self {
        Claims {
            sub,
            email,
            iat,
            exp: iat + ttl_secs,
        }
    }

    pub fn is_expired(&self, now: i64) -> bool {
        now >= self.exp
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn claims() -> Claims {
        Claims::new(
            UserId(42),
            Email::parse("parent@example.com").unwrap(),
            1_700_000_000,
            3600,
        )
    }

    #[test]
    fn exp_is_iat_plus_ttl() {
        let c = claims();
        assert_eq!(c.exp, c.iat + 3600);
    }

    #[test]
    fn not_expired_before_exp() {
        let c = claims();
        assert!(!c.is_expired(c.iat));
        assert!(!c.is_expired(c.exp - 1));
    }

    #[test]
    fn expired_at_and_after_exp() {
        let c = claims();
        assert!(c.is_expired(c.exp));
        assert!(c.is_expired(c.exp + 1));
    }
}
