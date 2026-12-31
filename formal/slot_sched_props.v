// Properties of slot_sched: the ring model below moves engine numbers exactly as
// engine.v moves their state (r -> b -> c -> a -> r; in fast mode a <-> r).
`default_nettype none
module slot_sched_props (input wire clk, input wire mode_we, input wire mode_d, input wire [3:0] tgt);
    reg       rst_n = 1'b0;
    reg [1:0] ph = 2'd0;
    always @(posedge clk) begin rst_n <= 1'b1; ph <= rst_n ? ph + 2'd1 : 2'd0; end

    // writes at least 4 clks apart
    reg [1:0] gap = 2'd0;
    wire [3:0] w = (gap == 2'd0 && rst_n) ? tgt : 4'd0;
    always @(posedge clk) gap <= |w ? 2'd3 : gap - (gap != 2'd0);

    wire slot2, slot2_req, now, late; wire [1:0] e1, e2; wire [7:0] pl;
    slot_sched dut (.clk(clk), .rst_n(rst_n), .ph(ph), .mode_we(mode_we && rst_n), .mode_d(mode_d),
        .w_tgt(w), .slot2(slot2), .slot2_req(slot2_req), .e1(e1), .e2(e2), .now(now), .late(late), .places(pl));

    // the ring
    reg [1:0] r = 2'd0, a = 2'd1, c = 2'd2, b = 2'd3;
    always @(posedge clk) if (rst_n) begin
        r <= a; a <= slot2 ? r : c;
        if (!slot2) begin b <= r; c <= b; end
    end

    // engine 0..3 owed a write that has not landed yet
    reg [3:0] owed = 4'd0;
    reg [2:0] age = 3'd0;
    wire [3:0] live = slot2 ? 4'b0011 : 4'b1111;       // parked engines drop writes
    wire       hit  = now || late;
    always @(posedge clk) begin
        owed <= (owed | w) & live & ~(4'd1 << e2);
        age  <= |w ? 3'd1 : (age == 3'd7 ? age : age + 3'd1);
    end

    always @* if (rst_n) begin
        // the state in each stage belongs to the engine the core thinks it does
        assert (r == e2);
        assert (a == e1);
        assert (pl[2*r +: 2] == 2'd0);
        assert (pl[2*a +: 2] == 2'd1);
        assert (pl[2*c +: 2] == 2'd2);
        assert (pl[2*b +: 2] == 2'd3);
        // no engine is ever in two places, or lost
        assert (r != a && r != b && r != c && a != b && a != c && b != c);
        // a write lands exactly when its engine is in stage 2, once
        assert (hit == (owed[e2] || w[e2]));
        assert (!(now && late));                         // never two writes at once
        assert (owed == 4'd0 || age <= 3'd3);            // within 4 clks of the strobe
    end

    reg was2 = 1'b0;
    always @(posedge clk) begin
        was2 <= slot2;
        if (rst_n && slot2 != was2 && $past(rst_n)) assert (ph == 2'd0);
        // the engine in stage 1 is in stage 2 on the next clk, across mode changes too
        if (rst_n && $past(rst_n)) assert (e2 == $past(e1));
        cover (rst_n && slot2 && !was2);
        cover (rst_n && !slot2 && was2);
        cover (rst_n && late && e2 == 2'd3);
    end
endmodule
`default_nettype wire
