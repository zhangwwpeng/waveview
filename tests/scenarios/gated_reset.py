from waveview import Diagram

d = Diagram(title="门控时钟 · 停钟期间异步复位", width=900, end=100)
clock = d.clock("gclk", period=10, gated=True)
clock.enable(8).disable(27).enable(48).disable(67).enable(88)
reset = d.wire("rst_n", init=1)
output = d.wire("data_q", init=0)
d.posedge(clock)(data_q=1)
start = d.at(32)(rst_n=0, data_q=0)
release = d.at(44)(rst_n=1)
resume = d.posedge(clock)(data_q=1)
d.region(reset, start, release, "异步复位")
d.marker(resume, "恢复采样")
d.expect_stable(output, start, resume)
assert [row["time"] for row in d.sample(clock)] == [
    "10ns",
    "20ns",
    "50ns",
    "60ns",
    "90ns",
]
