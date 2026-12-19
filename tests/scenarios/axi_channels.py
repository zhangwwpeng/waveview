from waveview import Diagram

d = Diagram(title="AXI4 单拍读写并发 · 两笔在途请求", end=90, width=1100)
clk = d.clock("aclk", period=10)
channels = {}
for name in ("aw", "w", "b", "ar", "r"):
    with d.group(name.upper()):
        valid = d.wire(name + "valid", init=0)
        ready = d.wire(name + "ready", init=int(name != "w"))
        channels[name] = (valid, ready)
        if name in ("aw", "ar"):
            d.bus(name + "addr", width=16)
        if name in ("w", "r"):
            d.bus(name + "data", width=8)
            d.wire(name + "last", init=1)

launch = d.posedge(clk, 2)(
    awvalid=1, awaddr=0x1000, arvalid=1, araddr=0x2000, wvalid=1, wdata=0xA1
)
first_addr = d.posedge(clk)(awaddr=0x1004, araddr=0x2004)
last_addr = d.posedge(clk)(awvalid=0, arvalid=0, wready=1, rvalid=1, rdata=0x31)
first_data = d.posedge(clk)(wdata=0xB2, bvalid=1, rdata=0x32, rready=0)
last_write = d.posedge(clk)(wvalid=0, rready=1)
finish = d.posedge(clk)(bvalid=0, rvalid=0)
d.region("wready", launch, last_addr, "写背压")
d.region("rready", first_data, last_write, "读背压")
d.measure(first_addr, last_write, "首笔写响应延迟")
d.caption("读写各两笔，同 ID 顺序返回。每笔仅一拍，省略固定控制字段。")
for name, expected in {
    "aw": [3, 4],
    "ar": [3, 4],
    "w": [5, 6],
    "b": [6, 7],
    "r": [5, 7],
}.items():
    beats = d.expect_handshake(clk, *channels[name], count=2)
    assert [beat["edge"] for beat in beats] == expected
d.expect_stable("wdata", launch, first_data)
d.expect_stable("rdata", first_data, finish)
