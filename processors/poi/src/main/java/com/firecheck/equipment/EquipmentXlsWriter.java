package com.firecheck.equipment;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;

import org.apache.poi.hssf.usermodel.HSSFCell;
import org.apache.poi.hssf.usermodel.HSSFCellStyle;
import org.apache.poi.hssf.usermodel.HSSFRow;
import org.apache.poi.hssf.usermodel.HSSFSheet;
import org.apache.poi.hssf.usermodel.HSSFWorkbook;
import org.apache.poi.ss.usermodel.CellType;
import org.apache.poi.ss.usermodel.Row.MissingCellPolicy;

public class EquipmentXlsWriter {
    private static final int FIRST_DATA_ROW = 1;
    private static final int LAST_DATA_ROW = 1022;
    private static final int COLUMN_COUNT = 8;

    public static void main(String[] args) throws Exception {
        if (args.length == 1 && args[0].equals("--paths-from-stdin")) {
            try (BufferedReader input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
                args = new String[] { input.readLine(), input.readLine(), input.readLine() };
            }
        }
        if (args.length != 3 || args[0] == null || args[1] == null || args[2] == null) {
            throw new IllegalArgumentException("Usage: EquipmentXlsWriter <template.xls> <rows.tsv> <output.xls>");
        }

        Path template = Path.of(args[0]);
        Path rowsTsv = Path.of(args[1]);
        Path output = Path.of(args[2]);
        Files.createDirectories(output.getParent());

        List<String[]> rows = readRows(rowsTsv);
        if (rows.size() > LAST_DATA_ROW - FIRST_DATA_ROW + 1) {
            throw new IllegalArgumentException("Too many rows for template: " + rows.size());
        }

        try (InputStream in = Files.newInputStream(template);
             HSSFWorkbook workbook = new HSSFWorkbook(in)) {
            HSSFSheet sheet = workbook.getSheetAt(0);
            HSSFCellStyle[] dataStyles = captureDataStyles(sheet);
            clearExistingData(sheet, dataStyles);
            for (int i = 0; i < rows.size(); i++) {
                writeRow(sheet, FIRST_DATA_ROW + i, rows.get(i), dataStyles);
            }
            if (sheet.getDataValidations().isEmpty()) {
                throw new IllegalStateException("Template data validations were lost before write.");
            }
            try (OutputStream out = Files.newOutputStream(output)) {
                workbook.write(out);
            }
        }
        System.out.println(output);
    }

    private static List<String[]> readRows(Path rowsTsv) throws Exception {
        List<String[]> rows = new ArrayList<>();
        try (BufferedReader reader = Files.newBufferedReader(rowsTsv, StandardCharsets.UTF_8)) {
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.isBlank()) {
                    continue;
                }
                String[] parts = line.split("\t", -1);
                String[] values = new String[COLUMN_COUNT];
                for (int i = 0; i < COLUMN_COUNT; i++) {
                    values[i] = i < parts.length ? unescape(parts[i]) : "";
                }
                rows.add(values);
            }
        }
        return rows;
    }

    private static String unescape(String value) {
        StringBuilder out = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            if (ch == '\\' && i + 1 < value.length()) {
                char next = value.charAt(++i);
                switch (next) {
                    case 't' -> out.append('\t');
                    case 'n' -> out.append('\n');
                    case 'r' -> out.append('\r');
                    case '\\' -> out.append('\\');
                    default -> out.append('\\').append(next);
                }
            } else {
                out.append(ch);
            }
        }
        return out.toString();
    }

    private static HSSFCellStyle[] captureDataStyles(HSSFSheet sheet) {
        HSSFCellStyle[] styles = new HSSFCellStyle[COLUMN_COUNT];
        HSSFRow sample = sheet.getRow(FIRST_DATA_ROW);
        for (int col = 0; col < COLUMN_COUNT; col++) {
            HSSFCell cell = sample == null ? null : sample.getCell(col);
            styles[col] = cell == null ? null : cell.getCellStyle();
        }
        return styles;
    }

    private static void clearExistingData(HSSFSheet sheet, HSSFCellStyle[] styles) {
        for (int rowIndex = FIRST_DATA_ROW; rowIndex <= LAST_DATA_ROW; rowIndex++) {
            HSSFRow row = sheet.getRow(rowIndex);
            if (row == null) {
                continue;
            }
            for (int col = 0; col < COLUMN_COUNT; col++) {
                HSSFCell cell = row.getCell(col, MissingCellPolicy.CREATE_NULL_AS_BLANK);
                if (styles[col] != null) {
                    cell.setCellStyle(styles[col]);
                }
                cell.setBlank();
            }
        }
    }

    private static void writeRow(HSSFSheet sheet, int rowIndex, String[] values, HSSFCellStyle[] styles) {
        HSSFRow row = sheet.getRow(rowIndex);
        if (row == null) {
            row = sheet.createRow(rowIndex);
        }
        for (int col = 0; col < COLUMN_COUNT; col++) {
            HSSFCell cell = row.getCell(col, MissingCellPolicy.CREATE_NULL_AS_BLANK);
            if (styles[col] != null) {
                cell.setCellStyle(styles[col]);
            }
            writeCell(cell, col, values[col] == null ? "" : values[col].trim());
        }
    }

    private static void writeCell(HSSFCell cell, int col, String value) {
        if (value.isEmpty()) {
            cell.setBlank();
            return;
        }
        if (col == 2) {
            try {
                cell.setCellValue(Double.parseDouble(value));
                return;
            } catch (NumberFormatException ignored) {
                cell.setCellType(CellType.STRING);
                cell.setCellValue(value);
                return;
            }
        }
        if (col == 3) {
            try {
                LocalDate localDate = LocalDate.parse(value);
                Date date = Date.from(localDate.atStartOfDay(ZoneId.systemDefault()).toInstant());
                cell.setCellValue(date);
                return;
            } catch (Exception ignored) {
                cell.setCellType(CellType.STRING);
                cell.setCellValue(value);
                return;
            }
        }
        cell.setCellType(CellType.STRING);
        cell.setCellValue(value);
    }
}
