import csv, io
from openpyxl import load_workbook
from src.report_export import export_csv,export_xlsx

def test_csv_preserves_raw_columns_and_blocks_formula():
 b=export_csv([{'name':'=1+1','n':3}]); rows=list(csv.reader(io.StringIO(b.decode('utf-8-sig'))));assert rows==[['name','n'],["'=1+1",'3']]

def test_xlsx_headers_totals_and_format():
 v={'layout':'pivot','title':'x','columns':[{'key':'shop','label':'门店','kind':'text'},{'key':'sales','label':'销售额','kind':'money','group':'销售'}],'rows':[['A',12.5],['合计',12.5]],'row_types':['data','total']};wb=load_workbook(io.BytesIO(export_xlsx(v)));ws=wb.active;assert ws['A1'].value=='门店';assert ws['B1'].value=='销售';assert ws.freeze_panes=='B3';assert ws['B4'].value==12.5
