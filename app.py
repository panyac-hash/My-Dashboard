from flask import Flask, render_template, jsonify
from flask.json.provider import DefaultJSONProvider
import numpy as np

class NumpyJSON(DefaultJSONProvider):
    def default(self, o):
        if isinstance(o, (np.integer,)): return int(o)
        if isinstance(o, (np.floating,)): return float(o)
        if isinstance(o, np.ndarray): return o.tolist()
        return super().default(o)

from flask import Flask, render_template, jsonify
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
import pandas as pd
import io

app = Flask(__name__)
app.json_provider_class = NumpyJSON
app.json = NumpyJSON(app)

SCOPES = [
    'https://www.googleapis.com/auth/drive.readonly',
]
SERVICE_ACCOUNT_FILE = 'service_account.json'

FILE_IDS = {
    'master':      '1zzHDfZtFACxk0nyqYY23oMVIPTRRMIek',  # sheets: Customer, Sales staff, Product
    'order_items': '1RzuUcRr9oLwgkHSbPZ25pDnSoZ2n4hu1',  # sheet: Sheet1
    'orders':      '1zlZwuu9SRmMEj7kYHYCw7nja7x_Ev-Dl',  # Orders file
}

SHEET_TABS = {
    'orders':      ('orders',      None),   # detect sheet name dynamically
    'order_items': ('order_items', 'Sheet1'),
    'customers':   ('master',      'Customer'),
    'staff':       ('master',      'Sales staff'),
    'products':    ('master',      'Product'),
}


def get_drive():
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE, scopes=SCOPES)
    return build('drive', 'v3', credentials=creds)


_cache = {}

def download_excel(drive, file_key):
    if file_key in _cache:
        return _cache[file_key]
    file_id = FILE_IDS[file_key]
    request = drive.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    buf.seek(0)
    _cache[file_key] = buf.read()
    return _cache[file_key]


def read_sheet(drive, sheet_key):
    file_key, tab = SHEET_TABS[sheet_key]
    data = download_excel(drive, file_key)
    if tab is None:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
        tab = wb.sheetnames[0]
    return pd.read_excel(io.BytesIO(data), sheet_name=tab)


def load_all():
    _cache.clear()
    drv = get_drive()
    orders = read_sheet(drv, 'orders')
    items = read_sheet(drv, 'order_items')
    customers = read_sheet(drv, 'customers')
    staff = read_sheet(drv, 'staff')
    products = read_sheet(drv, 'products')

    orders['Total_Amount'] = pd.to_numeric(orders['Total_Amount'], errors='coerce')
    orders['Net_Total'] = pd.to_numeric(orders['Net_Total'], errors='coerce')
    orders['Order_Date'] = pd.to_datetime(orders['Order_Date'], errors='coerce')
    items['Item_Total'] = pd.to_numeric(items['Item_Total'], errors='coerce')
    items['Quantity'] = pd.to_numeric(items['Quantity'], errors='coerce')

    return orders, items, customers, staff, products


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/metrics')
def metrics():
    orders, items, customers, staff, products = load_all()

    # Revenue uses Total_Amount (fallback to Item_Total sum per order)
    revenue_col = 'Total_Amount'

    # KPI summary
    total_revenue = orders[revenue_col].sum()
    total_orders = len(orders)
    avg_order = orders[revenue_col].mean()
    total_customers = customers['Customer_ID'].nunique()

    # Monthly revenue trend
    orders['month'] = orders['Order_Date'].dt.to_period('M').astype(str)
    monthly = (orders.groupby('month')[revenue_col]
               .sum().reset_index()
               .sort_values('month'))

    # Top customers by revenue
    cust_rev = (orders.merge(customers[['Customer_ID', 'FirstName', 'LastName', 'Restaurant_Name']],
                             on='Customer_ID', how='left')
                .groupby(['Customer_ID', 'Restaurant_Name'])[revenue_col]
                .sum().reset_index()
                .sort_values(revenue_col, ascending=False)
                .head(10))

    # Best selling products by revenue and quantity
    prod_rev = (items.groupby('Product_Name')
                .agg(revenue=('Item_Total', 'sum'), qty=('Quantity', 'sum'))
                .reset_index()
                .sort_values('revenue', ascending=False)
                .head(10))

    # Top sales staff
    staff_rev = (orders.merge(staff, on='Staff_ID', how='left')
                 .groupby(['Staff_ID', 'Staff_Name'])[revenue_col]
                 .sum().reset_index()
                 .sort_values(revenue_col, ascending=False))

    # Orders per channel
    if 'Channel' in customers.columns:
        channel = (orders.merge(customers[['Customer_ID', 'Channel']], on='Customer_ID', how='left')
                   .groupby('Channel').size().reset_index(name='count')
                   .sort_values('count', ascending=False))
    else:
        channel = pd.DataFrame(columns=['Channel', 'count'])

    # Revenue by restaurant type
    if 'RestaurantType' in customers.columns:
        res_type = (orders.merge(customers[['Customer_ID', 'RestaurantType']], on='Customer_ID', how='left')
                    .groupby('RestaurantType')[revenue_col]
                    .sum().reset_index()
                    .sort_values(revenue_col, ascending=False))
    else:
        res_type = pd.DataFrame(columns=['RestaurantType', revenue_col])

    # Product type mix
    if 'Product_Type' in products.columns:
        prod_type = (items.merge(products[['Product_Name', 'Product_Type']], on='Product_Name', how='left')
                     .groupby('Product_Type')['Item_Total']
                     .sum().reset_index()
                     .sort_values('Item_Total', ascending=False))
    else:
        prod_type = pd.DataFrame(columns=['Product_Type', 'Item_Total'])

    return jsonify({
        'kpi': {
            'total_revenue': round(total_revenue, 2),
            'total_orders': total_orders,
            'avg_order': round(avg_order, 2),
            'total_customers': total_customers,
        },
        'monthly_trend': {
            'labels': monthly['month'].tolist(),
            'values': monthly[revenue_col].round(2).tolist(),
        },
        'top_customers': {
            'labels': cust_rev['Restaurant_Name'].fillna('Unknown').tolist(),
            'values': cust_rev[revenue_col].round(2).tolist(),
        },
        'top_products': {
            'labels': prod_rev['Product_Name'].tolist(),
            'revenue': prod_rev['revenue'].round(2).tolist(),
            'qty': prod_rev['qty'].tolist(),
        },
        'top_staff': {
            'labels': staff_rev['Staff_Name'].fillna('Unknown').tolist(),
            'values': staff_rev[revenue_col].round(2).tolist(),
        },
        'channel_mix': {
            'labels': channel['Channel'].tolist(),
            'values': channel['count'].tolist(),
        },
        'restaurant_type': {
            'labels': res_type['RestaurantType'].tolist(),
            'values': res_type[revenue_col].round(2).tolist(),
        },
        'product_type': {
            'labels': prod_type['Product_Type'].tolist(),
            'values': prod_type['Item_Total'].round(2).tolist(),
        },
    })


if __name__ == '__main__':
    app.run(debug=True, port=5050)
