//! RLE codec for AOI binary masks (R4), column-major ("Fortran") order.
//!
//! Mirrors `headgaze_v01/application/aoi/rle.py`. Functions take pixel
//! iterators so the caller chooses the traversal order and no copy is made.
//!
//! Exactness notes:
//! - encode: runs start with a count of zeros (`0` when the first pixel is on),
//!   exactly like the NumPy reference;
//! - decode: `count <= 0` toggles the value but does not advance the cursor;
//!   out-of-range slices are clamped (Python slicing never errors);
//! - count tokens are accepted only in the shape `ws* [+-]? [0-9]+ ws*` with
//!   ASCII whitespace and an i64 range. Anything else returns `None`, so the
//!   Python caller runs the NumPy reference for that call (not an error).

/// Run lengths of `pixels` (true = on), starting with a run of off pixels.
pub fn run_lengths<I: IntoIterator<Item = bool>>(pixels: I) -> Vec<u64> {
    let mut counts = Vec::new();
    let mut cur = false;
    let mut run: u64 = 0;
    for on in pixels {
        if on != cur {
            counts.push(run);
            run = 0;
            cur = on;
        }
        run += 1;
    }
    counts.push(run);
    counts
}

/// `"{h},{w}:{c0},{c1},..."` as produced by the Python encoder.
pub fn format_rle(h: usize, w: usize, counts: &[u64]) -> String {
    let body = counts
        .iter()
        .map(|c| c.to_string())
        .collect::<Vec<_>>()
        .join(",");
    format!("{h},{w}:{body}")
}

/// Whitespace accepted around count tokens (the set Python `str.strip` removes for ASCII).
fn is_token_space(c: char) -> bool {
    matches!(c, ' ' | '\t' | '\n' | '\x0b' | '\x0c' | '\r')
}

/// Parse the comma-separated count part. `None` when any non-empty token is
/// outside the accepted grammar or does not fit in i64.
pub fn parse_counts(count_part: &str) -> Option<Vec<i64>> {
    let mut out = Vec::new();
    for tok in count_part.split(',') {
        let t = tok.trim_matches(is_token_space);
        if t.is_empty() {
            continue;
        }
        let digits = t.strip_prefix(['+', '-']).unwrap_or(t);
        if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        out.push(t.parse::<i64>().ok()?);
    }
    Some(out)
}

/// Fill a flat column-major buffer of `total` pixels from alternating run counts.
pub fn fill_flat(counts: &[i64], total: usize) -> Vec<u8> {
    let mut flat = vec![0u8; total];
    let mut curr: usize = 0;
    let mut val: u8 = 0;
    for &count in counts {
        if count > 0 {
            let c = usize::try_from(count).unwrap_or(usize::MAX);
            let start = curr.min(total);
            let end = curr.saturating_add(c).min(total);
            if start < end {
                flat[start..end].fill(val);
            }
            curr = curr.saturating_add(c);
        }
        val = 1 - val;
    }
    flat
}

/// Decode the count part of an RLE string into a flat buffer, or `None` for
/// the NumPy fallback.
pub fn decode_counts(count_part: &str, total: usize) -> Option<Vec<u8>> {
    let counts = parse_counts(count_part)?;
    Some(fill_flat(&counts, total))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn encode(h: usize, w: usize, col_major: &[bool]) -> String {
        format_rle(h, w, &run_lengths(col_major.iter().copied()))
    }

    #[test]
    fn encode_all_zero_has_single_zero_run() {
        assert_eq!(encode(2, 3, &[false; 6]), "2,3:6");
    }

    #[test]
    fn encode_all_one_starts_with_zero_count() {
        assert_eq!(encode(2, 2, &[true; 4]), "2,2:0,4");
    }

    #[test]
    fn encode_first_pixel_on_prepends_zero() {
        // column-major: on, off, off, on
        assert_eq!(encode(2, 2, &[true, false, false, true]), "2,2:0,1,2,1");
    }

    #[test]
    fn decode_negative_count_toggles_without_advancing() {
        // 0 for 2, skip -3 (value flips to 1 then back to 0 next), then 1 for 1
        let flat = fill_flat(&[2, -3, 1, 1], 4);
        assert_eq!(flat, vec![0, 0, 0, 1]);
    }

    #[test]
    fn decode_counts_exceeding_total_are_clamped() {
        assert_eq!(fill_flat(&[2, 10], 4), vec![0, 0, 1, 1]);
        assert_eq!(fill_flat(&[10, 2], 4), vec![0, 0, 0, 0]);
    }

    #[test]
    fn decode_accepts_whitespace_and_plus_sign() {
        assert_eq!(parse_counts(" 1 , ,+2, -0 ,\t3"), Some(vec![1, 2, 0, 3]));
        assert_eq!(decode_counts("+5", 5), Some(vec![0, 0, 0, 0, 0]));
    }

    #[test]
    fn decode_rejects_underscore_token() {
        assert_eq!(parse_counts("1_0"), None);
        assert_eq!(decode_counts("2,1_0", 4), None);
    }

    #[test]
    fn decode_rejects_overflow_and_non_ascii() {
        assert_eq!(parse_counts("99999999999999999999"), None);
        assert_eq!(parse_counts("\u{0661}"), None); // Arabic-Indic digit one
        assert_eq!(parse_counts("+"), None);
    }

    #[test]
    fn round_trip_through_fill() {
        let col = [false, true, true, false, false, true];
        let counts = run_lengths(col.iter().copied());
        let text: Vec<String> = counts.iter().map(|c| c.to_string()).collect();
        let parsed: Vec<i64> = text.iter().map(|s| s.parse().unwrap()).collect();
        let flat = fill_flat(&parsed, col.len());
        let expect: Vec<u8> = col.iter().map(|&b| b as u8).collect();
        assert_eq!(flat, expect);
    }
}
