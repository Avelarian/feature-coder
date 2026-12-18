use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct UserId(pub i64);

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Email(String);

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EmailError;

impl fmt::Display for EmailError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "invalid email address")
    }
}

impl std::error::Error for EmailError {}

impl Email {
    pub fn parse(value: impl Into<String>) -> Result<Self, EmailError> {
        let value = value.into();
        let domain = match value.splitn(2, '@').collect::<Vec<_>>()[..] {
            [local, domain] if !local.is_empty() && !domain.is_empty() => domain,
            _ => return Err(EmailError),
        };
        if value.len() > 254 || value.chars().any(char::is_whitespace) || !domain.contains('.') {
            return Err(EmailError);
        }
        Ok(Email(value))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// Newtype for a password hash so a plain password cannot be assigned by accident.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PasswordHash(String);

impl PasswordHash {
    pub fn new(hash: impl Into<String>) -> Self {
        PasswordHash(hash.into())
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct User {
    pub id: UserId,
    pub email: Email,
    pub password_hash: PasswordHash,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_a_normal_email() {
        let email = Email::parse("parent@example.com").unwrap();
        assert_eq!(email.as_str(), "parent@example.com");
    }

    #[test]
    fn rejects_emails_without_at_or_domain() {
        assert!(Email::parse("not-an-email").is_err());
        assert!(Email::parse("@example.com").is_err());
        assert!(Email::parse("parent@").is_err());
        assert!(Email::parse("parent@example").is_err());
        assert!(Email::parse("par ent@example.com").is_err());
    }

    #[test]
    fn password_hash_is_a_distinct_type() {
        let hash = PasswordHash::new("$argon2id$...");
        assert_eq!(hash.as_str(), "$argon2id$...");
    }

    #[test]
    fn user_holds_id_email_and_hash() {
        let user = User {
            id: UserId(1),
            email: Email::parse("parent@example.com").unwrap(),
            password_hash: PasswordHash::new("hash"),
        };
        assert_eq!(user.id, UserId(1));
    }
}
