// Flop model of latch_word for proofs of the blocks that use it (pe_fifo). It
// shows the written word right after the write edge, as the latches do.
// latch_word.sby proves it equal to the real latch_word; there the file is read
// with LATCH_MODEL_ALONE, which keeps the two module names apart.
`default_nettype none
`ifdef LATCH_MODEL_ALONE
module latch_word_model
`else
module latch_word
`endif
    #(parameter W = 32, parameter [W-1:0] RV = 0, parameter HASRST = 1)
    (input wire clk, input wire rst_n, input wire we, input wire [W-1:0] d_q, output wire [W-1:0] q);
    reg         we_q;
    reg [W-1:0] hold;
    assign q = (HASRST && !rst_n) ? RV : we_q ? d_q : hold;
    always @(posedge clk) begin we_q <= we; hold <= q; end
endmodule
`default_nettype wire
