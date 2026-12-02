// sync_tb.v: test wrapper joining sync_2ff and rst_sync for tb/test_sync.py.
`default_nettype none

module sync_tb (
    input  wire clk,
    input  wire rst_n,
    input  wire d,
    output wire q,
    output wire rst_core_n
);
    rst_sync u_rst (.clk(clk), .rst_n(rst_n), .rst_core_n(rst_core_n));
    sync_2ff #(.WIDTH(1)) u_sync (.clk(clk), .rst_n(rst_core_n), .d(d), .q(q));
endmodule
