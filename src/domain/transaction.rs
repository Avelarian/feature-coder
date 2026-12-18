use super::user::UserId;
use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct TransactionId(pub i64);

/// Money is stored as integer cents to avoid floating-point errors.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Amount(pub i64);

impl Amount {
    pub fn cents(value: i64) -> Self {
        Amount(value)
    }

    pub fn as_cents(&self) -> i64 {
        self.0
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TxType {
    Income,
    Expense,
}

/// Calendar date stored as validated components (no external date crate).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct TxDate {
    pub year: u16,
    pub month: u8,
    pub day: u8,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DateError;

impl fmt::Display for DateError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "invalid date")
    }
}

impl std::error::Error for DateError {}

impl TxDate {
    pub fn new(year: u16, month: u8, day: u8) -> Result<Self, DateError> {
        let leap =
            (year.is_multiple_of(4) && !year.is_multiple_of(100)) || year.is_multiple_of(400);
        let max_day = match month {
            1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
            4 | 6 | 9 | 11 => 30,
            2 if leap => 29,
            2 => 28,
            _ => return Err(DateError),
        };
        if day == 0 || day > max_day {
            return Err(DateError);
        }
        Ok(TxDate { year, month, day })
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Transaction {
    pub id: TransactionId,
    pub owner: UserId,
    pub amount: Amount,
    pub category: String,
    pub note: Option<String>,
    pub date: TxDate,
    pub tx_type: TxType,
}

impl Transaction {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        id: TransactionId,
        owner: UserId,
        amount: Amount,
        category: impl Into<String>,
        note: Option<String>,
        date: TxDate,
        tx_type: TxType,
    ) -> Self {
        Transaction {
            id,
            owner,
            amount,
            category: category.into(),
            note,
            date,
            tx_type,
        }
    }

    /// Sort in place, newest first (then highest id first for same-day ties).
    pub fn sort_newest_first(list: &mut [Transaction]) {
        list.sort_by(|a, b| b.date.cmp(&a.date).then(b.id.0.cmp(&a.id.0)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample(id: i64, year: u16, month: u8, day: u8) -> Transaction {
        Transaction::new(
            TransactionId(id),
            UserId(1),
            Amount::cents(1000),
            "groceries",
            None,
            TxDate::new(year, month, day).unwrap(),
            TxType::Expense,
        )
    }

    #[test]
    fn amount_is_integer_cents() {
        assert_eq!(Amount::cents(-2599).as_cents(), -2599);
    }

    #[test]
    fn date_validation_rejects_bad_dates() {
        assert!(TxDate::new(2024, 2, 29).is_ok()); // leap year
        assert!(TxDate::new(2023, 2, 29).is_err());
        assert!(TxDate::new(2024, 13, 1).is_err());
        assert!(TxDate::new(2024, 0, 10).is_err());
        assert!(TxDate::new(2024, 4, 31).is_err());
    }

    #[test]
    fn sort_newest_first_orders_by_date_desc() {
        let mut list = vec![
            sample(1, 2024, 1, 10),
            sample(2, 2024, 3, 5),
            sample(3, 2024, 2, 1),
        ];
        Transaction::sort_newest_first(&mut list);
        let ids: Vec<i64> = list.iter().map(|t| t.id.0).collect();
        assert_eq!(ids, vec![2, 3, 1]);
    }

    #[test]
    fn same_day_ties_break_by_highest_id() {
        let mut list = vec![sample(1, 2024, 3, 5), sample(7, 2024, 3, 5)];
        Transaction::sort_newest_first(&mut list);
        assert_eq!(list[0].id, TransactionId(7));
    }
}
