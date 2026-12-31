// Properties of latch_word + clk_gate: outside the clk-high half of a write, the
// latch word equals a flop word written at the same edge. Clocks are modeled
// step by step (gclk = the solver's time step), so the latches' open and closed
// halves are both covered. Zero-delay model: timing is STA's job.
`default_nettype none
module latch_word_props #(parameter HASRST = 1) (
    input wire clk, input wire we_i, input wire [3:0] d_i, input wire rst_i);
    localparam [3:0] RV = 4'b1010;
    (* gclk *) reg tick;

    // inputs come from flops, as in core.v and pe_fifo.v
    reg we = 1'b0, rst_n = 1'b0;
    reg [3:0] d_q = 4'd0;
    always @(posedge clk) begin we <= we_i; rst_n <= rst_i; d_q <= d_i; end

    wire [3:0] q;
    latch_word #(.W(4), .RV(RV), .HASRST(HASRST)) dut (.clk(clk), .rst_n(rst_n), .we(we), .d_q(d_q), .q(q));
    wire [3:0] qm;
    latch_word_model #(.W(4), .RV(RV), .HASRST(HASRST)) model (.clk(clk), .rst_n(rst_n), .we(we), .d_q(d_q), .q(qm));

    // reference: at an edge with we, the word takes the value d_q has after it
    reg [3:0] ref_q = RV;
    reg       known = 1'b0;
    always @(posedge clk) begin
        if (HASRST && !rst_i) begin ref_q <= RV; known <= 1'b1; end
        else if (we)          begin ref_q <= d_i; known <= 1'b1; end
    end

    reg clk1 = 1'b0, seen = 1'b0;
    reg [3:0] q1;
    always @(posedge tick) begin
        clk1 <= clk; q1 <= q; seen <= 1'b1;
    end
    always @* begin
        if (known) assert (q == ref_q);                       // in both halves of every clk
        if (known) assert (qm == ref_q);                      // the model used in the FIFO proof
        if (HASRST && !rst_n && known) assert (q == RV);
        if (seen && !clk) assert (q == q1 || clk1);           // closed while clk is low
    end
    always @(posedge tick) begin
        cover (known && rst_n && q == 4'b0101 && !clk);
        cover (known && rst_n && we && clk && !clk1);
    end
endmodule
`default_nettype wire
