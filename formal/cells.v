// Logic function of the two library cells latch_word uses (from the PDK's
// sg13cmos5l_stdcell.v, without timing checks).
module sg13cmos5l_lgcp_1 (output GCLK, input CLK, input GATE);
    reg q; always @* if (!CLK) q = GATE;
    assign GCLK = CLK & q;
endmodule
module sg13cmos5l_dlhrq_1 (output reg Q, input D, input GATE, input RESET_B);
    always @* if (!RESET_B) Q = 1'b0; else if (GATE) Q = D;
endmodule
