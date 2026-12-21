"""Safe spreadsheet and raw CSV export."""
import csv
import io


def _safe(value):
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def export_csv(rows):
    buf=io.StringIO(newline=''); w=csv.writer(buf)
    if rows:
        keys=list(dict.fromkeys(k for r in rows for k in r)); w.writerow([_safe(k) for k in keys])
        for r in rows: w.writerow([_safe(r.get(k)) for k in keys])
    return buf.getvalue().encode('utf-8-sig')


def export_xlsx(view):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    if not isinstance(view,dict) or not isinstance(view.get('columns'),list) or not isinstance(view.get('rows'),list): raise ValueError('invalid report view')
    wb=Workbook(); ws=wb.active; ws.title='智能报表'
    cols=view['columns']; grouped=any(c.get('group') for c in cols)
    if grouped:
        for i,c in enumerate(cols,1): ws.cell(1,i,c.get('group') or c.get('label'))
        for i,c in enumerate(cols,1): ws.cell(2,i,c.get('label'))
        ws.freeze_panes='B3'; start=3
    else:
        for i,c in enumerate(cols,1): ws.cell(1,i,c.get('label'))
        ws.freeze_panes='B2'; start=2
    for ci,c in enumerate(cols,1):
        for ri,row in enumerate(view['rows'],start):
            v=row[ci-1] if ci-1<len(row) else None
            if isinstance(v,str) and v[:1] in ('=','+','-','@','\t','\r'): v="'"+v
            cell=ws.cell(ri,ci,v)
            cell.number_format = '0.00%' if c.get('kind')=='percent' else '#,##0.00' if c.get('kind')=='money' else '#,##0' if c.get('kind')=='number' else 'General'
    for row in ws.iter_rows(min_row=1,max_row=start-1):
        for cell in row: cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='17365D');cell.alignment=Alignment(horizontal='center')
    for idx,c in enumerate(cols,1): ws.column_dimensions[get_column_letter(idx)].width=min(32,max(12,len(str(c.get('label','')))*2+4))
    buf=io.BytesIO();wb.save(buf);return buf.getvalue()
