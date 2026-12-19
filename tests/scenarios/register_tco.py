from waveview import Diagram

d = Diagram(title="寄存器采样 · 建立、保持与输出延迟", width=900, end=30, theme="light")
clock = d.clock("clk", period=10, tco="1.5ns")
source = d.wire("din", init=0)
output = d.wire("dout", init=0)
setup = d.at(7)(din=1)
sample = clock.posedge(2)
driven = d.posedge(clock)(dout=1)
hold = d.at(13)(din=0)
d.posedge(clock)(dout=0)
d.measure(setup, sample, "建立 3ns")
d.measure(sample, hold, "保持 3ns")
d.measure(sample, driven, "tco 1.5ns")
d.note(clock, driven, "采样沿")
d.expect_stable(source, setup, hold)
d.expect_stable(output, sample, driven)
rows = d.sample(clock)
assert rows[1]["signals"]["dout"] == {"sampled": "0", "after": "1", "changed": True}
assert rows[2]["signals"]["dout"]["sampled"] == "1"
