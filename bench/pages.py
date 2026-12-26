"""Loopback only: no accounts, remote mutations, or third-party JS on task pages."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

CARDS = "".join(f"<article>Sample {i}<br>{i * 31 % 100}%</article>" for i in range(60))
DASH = (
    """<title>Dashboard</title><style>body{background:#16263a;color:white;font:18px system-ui}main{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}article{border-radius:8px;padding:12px;background:linear-gradient(125deg,#4573ac,#25536b)}</style>
<button onclick="if(event.isTrusted) document.querySelector('h1').textContent='Count '+(++window.n)">Run</button><script>window.n=0</script><h1>Count 0</h1><main>"""
    + CARDS
    + "</main>"
)
ITEMS = [
    "Mouse",
    "Stand",
    "Keyboard",
    "Headset",
    "Monitor",
    "Cable",
    "Case",
    "Lamp",
    "Adapter",
    "Hub",
    "Tablet",
    "Charger",
    "Sleeve",
    "Card",
    "Pen",
    "Camera",
    "Speaker",
    "Clock",
    "Router",
    "Battery",
    "Dock",
    "Microphone",
    "SSD",
    "Printer",
]
SHOP = (
    """<title>Shop</title><style>main{display:grid;grid-template-columns:repeat(4,1fr)} article{padding:8px;border:1px solid #ccc}</style><h1>Store</h1><button onclick="review()">View cart</button><main>"""
    + "".join(
        f'<article><h2>{name}</h2><p>Price: ${price}. In stock, ships in two days.</p><button onclick="add(this,{price})">Add {name}</button></article>'
        for price, name in enumerate(ITEMS, 10)
    )
    + """</main><script>
let basket=[],total=0;
function add(b,n){basket.push(b.textContent.slice(4));total+=n;b.disabled=true;b.textContent='Added '+basket.at(-1);}
function review(){document.body.innerHTML=`<h1>Review</h1><p>${basket.join(', ')}, total $${total}</p><button onclick="finish()">Confirm order</button>`}
function finish(){document.body.innerHTML=`<h1>Confirmed</h1><p>${basket.join(', ')}, total $${total}</p>`}
</script>"""
)
FORM = """<title>Form</title><label>Name<input></label><button onclick="if(event.isTrusted)document.querySelector('output').textContent='Saved '+document.querySelector('input').value">Save</button><output>Waiting</output>"""
INVOICES = (
    """<title>Accounts</title><h1>Invoices</h1><table><tr><th>Invoice</th><th>State</th><th>Amount</th></tr>"""
    + "".join(
        f"<tr><td>INV-{700 + i}</td><td>{'Open' if i % 3 == 1 else 'Paid'}</td><td>${(i * 67 + 39) % 187}</td></tr>"
        for i in range(12)
    )
    + "</table>"
)
SHADOW = """<title>Shadow</title><output>Waiting</output><div id="host"></div><script>
let b=document.createElement('button');b.textContent='Inside shadow';b.onclick=e=>{if(e.isTrusted)document.querySelector('output').textContent='Shadow accepted'};document.querySelector('#host').attachShadow({mode:'open'}).append(b)</script>"""
FRAME = """<title>Frame</title><output>Waiting</output><iframe src="/child"></iframe>"""
CHILD = """<button onclick="if(event.isTrusted)parent.document.querySelector('output').textContent='Frame accepted'">Inside frame</button>"""
REACT = """<title>Inventory</title><script src=/react.js></script><script src=/react-dom.js></script>
<style>body{font:15px system-ui} td,th{padding:4px 16px}tr:nth-child(even){background:#eee}</style><div id=app></div><script>
const h=React.createElement, state=React.useState;
const data=Array.from({length:2000},(_,i)=>({sku:'SKU-'+(i+1000),name:'Item '+i,region:['East','West','South','North'][i%4],price:(i*37)%709,stock:i%13}));
function Row({p,edit}){return h('tr',null,...Object.values(p).map((v,i)=>h('td',{key:i},v)),h('td',null,h('button',{onClick:()=>edit(p)},'Inspect '+p.sku)))}
function Inventory(){const [query,setQuery]=state(''),[rev,reverse]=state(false),[index,page]=state(0),[item,edit]=state(null);
const rows=React.useMemo(()=>data.filter(p=>p.sku.includes(query)).sort((a,b)=>rev?b.price-a.price:a.price-b.price),[query,rev]);
return h('main',null,h('h1',null,'Inventory dashboard'),h('input',{'aria-label':'Filter SKU',value:query,onChange:e=>{setQuery(e.target.value);page(0)}}),h('button',{onClick:()=>reverse(!rev)},'Sort by price'),h('button',{disabled:!index,onClick:()=>page(index-1)},'Previous'),h('button',{disabled:(index+1)*50>=rows.length,onClick:()=>page(index+1)},'Next'),h('output',null,`${rows.length} records, page ${index+1}`),item&&h('aside',null,`Selected ${item.sku} in ${item.region}`),h('table',null,h('thead',null,h('tr',null,...['SKU','Name','Region','Price','Stock','Details'].map(v=>h('th',{key:v},v)))),h('tbody',null,...rows.slice(index*50,index*50+50).map(p=>h(Row,{p,key:p.sku,edit})))))}
ReactDOM.createRoot(document.getElementById('app')).render(h(Inventory));</script>"""
PAGES = {
    "/dash": DASH,
    "/shop": SHOP,
    "/form": FORM,
    "/shadow": SHADOW,
    "/frame": FRAME,
    "/child": CHILD,
    "/react": REACT,
    "/invoices": INVOICES,
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/react.js", "/react-dom.js"):
            mod = path[1:-3]
            data = Path(f"node_modules/{mod}/umd/{mod}.production.min.js").read_bytes()
            mime = "text/javascript"
        elif path in PAGES:
            data = ("<!doctype html><meta charset=utf-8>" + PAGES[path]).encode()
            mime = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"
