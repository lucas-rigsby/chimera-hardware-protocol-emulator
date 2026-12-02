// sync_2ff.v: 2-flop synchronizer for independent asynchronous 1-bit levels
// (R10, microarch section 5). Each bit is its own crossing; multi-bit buses are
// NOT made coherent (microarch risk R-6: pins may appear one clk apart).
//
// Latency: an input change captured by the first flop at edge k is on `q` after
// edge k+1, so it is visible to logic in the cycle that starts at edge k+1 (R10).
`default_nettype none

module sync_2ff #(
    parameter integer WIDTH = 1,
    parameter [WIDTH-1:0] INIT = {WIDTH{1'b0}}
) (
    input  wire             clk,
    input  wire             rst_n,     // synchronous, active low
    input  wire [WIDTH-1:0] d,         // asynchronous inputs
    output wire [WIDTH-1:0] q
);
    (* async_reg = "true" *) reg [WIDTH-1:0] s1;
    (* async_reg = "true" *) reg [WIDTH-1:0] s2;
    always @(posedge clk) begin
        if (!rst_n) begin
            s1 <= INIT;
            s2 <= INIT;
        end else begin
            s1 <= d;
            s2 <= s1;
        end
    end
    assign q = s2;
endmodule
