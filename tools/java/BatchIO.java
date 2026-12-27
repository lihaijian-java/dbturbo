package io.github.dbturbo;

import java.math.BigDecimal;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.sql.Date;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Time;
import java.sql.Timestamp;
import java.util.HexFormat;

/** Batch the language boundary only. SQL, transaction control and checks stay with the caller. */
public final class BatchIO {
    private final ResultSet rs;
    private final String kinds;
    private boolean eof;
    private static final HexFormat HEX = HexFormat.of();

    public BatchIO(ResultSet rs, String kinds) {
        this.rs = rs;
        this.kinds = kinds;
    }

    // Values are tagged by the same conversion rules used for single-row writes.
    // Null stays null and text is never parsed as SQL. Never retry a partial batch.
    public static void bind(PreparedStatement stmt, int[] types, String[] fields) throws SQLException {
        int width = types.length;
        if (width == 0 || fields.length % width != 0) throw new SQLException("Invalid JDBC batch shape");
        for (int pos = 0; pos < fields.length;) {
            for (int i = 1; i <= width; i++) {
                String field = fields[pos++];
                if (field == null) {
                    stmt.setNull(i, types[i - 1]);
                    continue;
                }
                String value = field.substring(1);
                switch (field.charAt(0)) {
                    case 'N' -> stmt.setBigDecimal(i, new BigDecimal(value));
                    case 'S' -> stmt.setString(i, value);
                    case 'U' -> stmt.setNString(i, value);
                    case 'B' -> stmt.setBoolean(i, field.charAt(1) == '1');
                    case 'X' -> stmt.setBytes(i, HEX.parseHex(value));
                    case 'D' -> stmt.setDate(i, Date.valueOf(value));
                    case 'T' -> stmt.setTime(i, Time.valueOf(value));
                    case 'Z' -> stmt.setTimestamp(i, Timestamp.valueOf(value));
                    default -> throw new SQLException("Unknown JDBC binding");
                }
            }
            stmt.addBatch();
        }
    }

    private static void quote(StringBuilder out, String text) throws SQLException {
        if (text == null) {
            out.append("null");
            return;
        }
        out.append('"');
        int start = 0;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '"' || c == '\\' || c < 32) {
                out.append(text, start, i);
                if (c < 32) out.append("\\u00").append(HEX.toHexDigits((byte)c));
                else out.append('\\').append(c);
                start = i + 1;
            } else if (Character.isSurrogate(c)) {
                if (i + 1 >= text.length() || !Character.isSurrogatePair(c, text.charAt(i + 1))) {
                    throw new SQLException("Invalid Unicode in JDBC text");
                }
                i++;
            }
        }
        out.append(text, start, text.length()).append('"');
    }

    // Match the existing checkpoint format byte-for-byte: compact ASCII JSON,
    // quoted normalized numbers, lowercase hex blobs and literal booleans.
    private static void canonical(StringBuilder out, String text) throws SQLException {
        if (text == null) {
            out.append("null");
            return;
        }
        out.append('"');
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            switch (c) {
                case '"', '\\' -> out.append('\\').append(c);
                case '\b' -> out.append("\\b");
                case '\f' -> out.append("\\f");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (c >= 32 && c < 127) out.append(c);
                    else if (!Character.isSurrogate(c)) out.append("\\u").append(HEX.toHexDigits(c));
                    else {
                        if (i + 1 >= text.length() || !Character.isSurrogatePair(c, text.charAt(i + 1))) {
                            throw new SQLException("Invalid Unicode in JDBC text");
                        }
                        out.append("\\u").append(HEX.toHexDigits(c))
                           .append("\\u").append(HEX.toHexDigits(text.charAt(++i)));
                    }
                }
            }
        }
        out.append('"');
    }

    private static String temporal(String text) {
        if (text == null) return null;
        String s = text.replace('T', ' ');
        if (s.indexOf('.') >= 0) {
            int end = s.length();
            while (end > 0 && s.charAt(end - 1) == '0') --end;
            while (end > 0 && s.charAt(end - 1) == '.') --end;
            s = s.substring(0, end);
        }
        return s.endsWith(" 00:00:00") ? s.substring(0, s.length() - 9) : s;
    }

    // Hash and reduce the actual rows returned by the driver's ResultSet.
    // Do not ask a database for an implementation-dependent table checksum.
    public static String[] totals(ResultSet rs, String kinds) throws SQLException, NoSuchAlgorithmException {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        BigInteger sum = BigInteger.ZERO;
        long rows = 0;
        StringBuilder out = new StringBuilder(256);
        while (rs.next()) {
            out.setLength(0);
            out.append('[');
            for (int i = 1; i <= kinds.length(); i++) {
                if (i > 1) out.append(',');
                switch (kinds.charAt(i - 1)) {
                    case 'N' -> {
                        BigDecimal v = rs.getBigDecimal(i);
                        if (v == null) out.append("null");
                        else out.append('"').append(v.stripTrailingZeros().toPlainString()).append('"');
                    }
                    case 'X' -> {
                        byte[] v = rs.getBytes(i);
                        if (v == null) out.append("null");
                        else {
                            out.append('"');
                            HEX.formatHex(out, v);
                            out.append('"');
                        }
                    }
                    case 'B' -> {
                        boolean v = rs.getBoolean(i);
                        out.append(rs.wasNull() ? "null" : v ? "true" : "false");
                    }
                    case 'D' -> canonical(out, temporal(rs.getString(i)));
                    case 'S' -> canonical(out, rs.getString(i));
                    default -> throw new SQLException("Unknown JDBC result type");
                }
            }
            byte[] bytes = out.append(']').toString().getBytes(StandardCharsets.US_ASCII);
            sum = sum.add(new BigInteger(1, digest.digest(bytes)));
            rows++;
        }
        String hex = sum.and(BigInteger.ONE.shiftLeft(256).subtract(BigInteger.ONE)).toString(16);
        return new String[]{Long.toString(rows), "0".repeat(64 - hex.length()) + hex};
    }

    // Bounded, complete rows. No intermediate boxed JPype object per field.
    // Numeric literals are read as Decimal by Python, including large integers.
    public String nextBlock() throws SQLException {
        if (eof) return null;
        StringBuilder out = new StringBuilder(1024);
        out.append('[');
        int rows = 0;
        while (rows < 2048 && out.length() < 1024 * 1024) {
            if (!rs.next()) {
                eof = true;
                break;
            }
            if (rows++ != 0) out.append(',');
            out.append('[');
            for (int i = 1; i <= kinds.length(); i++) {
                if (i > 1) out.append(',');
                switch (kinds.charAt(i - 1)) {
                    case 'N' -> {
                        BigDecimal value = rs.getBigDecimal(i);
                        out.append(value == null ? "null" : value.toPlainString());
                    }
                    case 'X' -> {
                        byte[] value = rs.getBytes(i);
                        if (value == null) out.append("null");
                        else {
                            out.append('"');
                            HEX.formatHex(out, value);
                            out.append('"');
                        }
                    }
                    case 'B' -> {
                        boolean value = rs.getBoolean(i);
                        out.append(rs.wasNull() ? "null" : value ? "true" : "false");
                    }
                    case 'S' -> quote(out, rs.getString(i));
                    default -> throw new SQLException("Unknown JDBC result type");
                }
            }
            out.append(']');
        }
        return rows == 0 ? null : out.append(']').toString();
    }
}
