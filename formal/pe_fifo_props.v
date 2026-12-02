// pe_fifo_props.v: formal harness for pe_fifo (P3, R4).
//
// The reference is a shift-register queue per FIFO (written differently from the
// RTL's circular buffer): pop shifts every entry down, push writes at the tail.
// The RTL must agree with it on level, full, empty and head data in every cycle,
// which proves P3: no word is lost or duplicated, order is kept, and levels stay
// within depth (4, or 8 when joined).
`default_nettype none

module pe_fifo_props #(
    parameter integer WIDTH = 2      // data independence: the FIFO never inspects data
) (
    input wire        clk,
    input wire        rst_n,
    input wire [1:0]  join_mode,
    input wire        tx_push, tx_pop, rx_push, rx_pop,
    input wire [WIDTH-1:0] tx_wdata, rx_wdata
);
    wire [WIDTH-1:0] tx_head, rx_head;
    wire [3:0]  tx_level, rx_level;
    wire        tx_full, tx_empty, rx_full, rx_empty;

    pe_fifo #(.WIDTH(WIDTH)) dut (.clk(clk), .rst_n(rst_n), .join_mode(join_mode),
                 .tx_push(tx_push), .tx_wdata(tx_wdata), .tx_pop(tx_pop), .tx_head(tx_head),
                 .tx_level(tx_level), .tx_full(tx_full), .tx_empty(tx_empty),
                 .rx_push(rx_push), .rx_wdata(rx_wdata), .rx_pop(rx_pop), .rx_head(rx_head),
                 .rx_level(rx_level), .rx_full(rx_full), .rx_empty(rx_empty));

`ifdef FORMAL
    reg init = 1'b1;
    always @(posedge clk) init <= 1'b0;
    always @(*) if (init) assume (!rst_n);            // start from reset (R1)
    always @(*) assume (join_mode != 2'b11);           // R7: both joins illegal

    // ---- reference queues ------------------------------------------------
    reg [WIDTH-1:0] mt [0:7];
    reg [WIDTH-1:0] mr [0:7];
    reg [3:0]  nt, nr;
    reg [1:0]  jq;
    wire [3:0] dt = join_mode == 2'b01 ? 4'd8 : (join_mode == 2'b10 ? 4'd0 : 4'd4);
    wire [3:0] dr = join_mode == 2'b10 ? 4'd8 : (join_mode == 2'b01 ? 4'd0 : 4'd4);
    wire pt = tx_pop & (nt != 0), wt = tx_push & (nt < dt);
    wire pr = rx_pop & (nr != 0), wr = rx_push & (nr < dr);
    integer i;
    always @(posedge clk) begin
        if (!rst_n || join_mode != jq) begin
            nt <= 0; nr <= 0; jq <= join_mode;
        end else begin
            for (i = 0; i < 7; i = i + 1) begin
                if (pt) mt[i] <= mt[i+1];
                if (pr) mr[i] <= mr[i+1];
            end
            if (wt) mt[nt - {3'd0, pt}] <= tx_wdata;
            if (wr) mr[nr - {3'd0, pr}] <= rx_wdata;
            nt <= nt + wt - pt;
            nr <= nr + wr - pr;
        end
    end

    // ---- P3 / R4 ----------------------------------------------------------
    always @(posedge clk) if (!init && rst_n && join_mode == jq) begin
        assert (tx_level == nt && rx_level == nr);
        assert (tx_level <= dt && rx_level <= dr);
        assert (tx_full == (nt >= dt) && rx_full == (nr >= dr));
        assert (tx_empty == (nt == 0) && rx_empty == (nr == 0));
        if (nt != 0) assert (tx_head == mt[0]);
        if (nr != 0) assert (rx_head == mr[0]);
    end

    // ---- reachability (keeps the proof from being vacuous) ---------------
    always @(posedge clk) begin
        cover (rst_n && join_mode == 2'b01 && tx_level == 4'd8);
        cover (rst_n && join_mode == 2'b00 && tx_full && rx_full && tx_pop && tx_push);
        cover (rst_n && join_mode == 2'b10 && rx_level == 4'd8 && rx_pop);
    end
`endif
endmodule
