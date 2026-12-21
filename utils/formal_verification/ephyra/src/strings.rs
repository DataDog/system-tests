//! String generators shared by the properties.

use ephyra::{BoxGen, GenExt, gens};

pub fn chars(s: &str) -> Vec<char> {
    s.chars().collect()
}

/// Strings of `short` length most of the time, long ones (to reach the 256-char dd value limit) otherwise.
pub fn short_or_long(alphabet: &str, short: std::ops::RangeInclusive<usize>) -> BoxGen<String> {
    gens::frequency(vec![
        (4, gens::string_len(gens::pick_from(chars(alphabet)), short).boxed()),
        // one repeated char: shrinks to the shortest failing length without touching every char
        (
            1,
            (gens::pick_from(chars(alphabet)), gens::int(150usize..=240))
                .iso(
                    |(c, n): (char, usize)| c.to_string().repeat(n),
                    |s: &String| (s.chars().next().unwrap_or('a'), s.len()),
                )
                .boxed(),
        ),
    ])
    .boxed()
}
