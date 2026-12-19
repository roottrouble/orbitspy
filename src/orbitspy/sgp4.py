"""Pure-Python SGP4 / SDP4 orbit propagator.

This is an implementation of the "improved" SGP4 model described in
Vallado, Crawford, Hujsak & Kelso, "Revisiting Spacetrack Report #3"
(AIAA 2006-6753), using the WGS-72 gravity constants that NORAD element
sets are generated with.  It handles both near-Earth (period < 225 min,
SGP4) and deep-space (period >= 225 min, SDP4, with lunar-solar
perturbations and the 12 h / 24 h resonances) orbits.

Output is in the TEME frame: positions in km, velocities in km/s.

The module depends only on the Python standard library.
"""

from __future__ import annotations

from math import atan2, cos, fabs, floor, fmod, pi, sin, sqrt

TWOPI = 2.0 * pi
DEG2RAD = pi / 180.0

# --- WGS-72 constants -------------------------------------------------------
MU = 398600.8  # km^3/s^2
RADIUS_EARTH_KM = 6378.135
XKE = 60.0 / sqrt(RADIUS_EARTH_KM**3 / MU)  # sqrt(GM) in earth radii^1.5/min
TUMIN = 1.0 / XKE
J2 = 0.001082616
J3 = -0.00000253881
J4 = -0.00000165597
J3OJ2 = J3 / J2
VKMPERSEC = RADIUS_EARTH_KM * XKE / 60.0
X2O3 = 2.0 / 3.0


class SGP4Error(Exception):
    """Raised when the propagator cannot produce a valid state."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


_ERRORS = {
    1: "mean eccentricity out of range (0 <= e < 1)",
    2: "mean motion is less than or equal to zero",
    3: "perturbed eccentricity out of range",
    4: "semi-latus rectum is negative",
    6: "satellite has decayed (below the Earth's surface)",
}


def gstime(jdut1: float) -> float:
    """Greenwich mean sidereal time (IAU-82) in radians for a UT1 Julian date."""
    tut1 = (jdut1 - 2451545.0) / 36525.0
    temp = (
        -6.2e-6 * tut1**3
        + 0.093104 * tut1**2
        + (876600.0 * 3600.0 + 8640184.812866) * tut1
        + 67310.54841
    )
    temp = (temp * DEG2RAD / 240.0) % TWOPI
    if temp < 0.0:
        temp += TWOPI
    return temp


class SGP4:
    """An initialised SGP4/SDP4 propagator for one element set.

    Angles are given in degrees and mean motion in revolutions/day (the units
    used by TLE and OMM files); everything is converted internally.
    """

    def __init__(
        self,
        epoch_jd: float,
        bstar: float,
        inclo_deg: float,
        nodeo_deg: float,
        ecco: float,
        argpo_deg: float,
        mo_deg: float,
        no_rev_per_day: float,
        afspc_mode: bool = False,
    ):
        # afspc_mode=False (default) is the "improved" mode used to generate the
        # published verification results.  True reproduces the legacy AFSPC
        # quirks (node wrap-around in the low-inclination Lyddane branch and the
        # older sidereal-time formula); the two differ only in rare cases.
        self.afspc = afspc_mode
        self.epoch_jd = epoch_jd
        self.bstar = bstar
        self.ecco = ecco
        self.inclo = inclo_deg * DEG2RAD
        self.nodeo = nodeo_deg * DEG2RAD
        self.argpo = argpo_deg * DEG2RAD
        self.mo = mo_deg * DEG2RAD
        self.no_kozai = no_rev_per_day * TWOPI / 1440.0  # rad/min
        self._init()

    # ------------------------------------------------------------------ init
    def _init(self) -> None:
        temp4 = 1.5e-12
        ecco = self.ecco
        inclo = self.inclo
        argpo = self.argpo
        nodeo = self.nodeo
        mo = self.mo
        bstar = self.bstar

        if not (0.0 <= ecco < 1.0):
            raise SGP4Error(1, _ERRORS[1])
        if self.no_kozai <= 0.0:
            raise SGP4Error(2, _ERRORS[2])

        ss = 78.0 / RADIUS_EARTH_KM + 1.0
        qzms2t = ((120.0 - 78.0) / RADIUS_EARTH_KM) ** 4

        # ---- initl: recover Brouwer mean motion --------------------------
        eccsq = ecco * ecco
        omeosq = 1.0 - eccsq
        rteosq = sqrt(omeosq)
        cosio = cos(inclo)
        cosio2 = cosio * cosio

        ak = (XKE / self.no_kozai) ** X2O3
        d1 = 0.75 * J2 * (3.0 * cosio2 - 1.0) / (rteosq * omeosq)
        del_ = d1 / (ak * ak)
        adel = ak * (1.0 - del_ * del_ - del_ * (1.0 / 3.0 + 134.0 * del_ * del_ / 81.0))
        del_ = d1 / (adel * adel)
        no = self.no_kozai / (1.0 + del_)  # un-Kozai'd mean motion
        ao = (XKE / no) ** X2O3
        sinio = sin(inclo)
        po = ao * omeosq
        con42 = 1.0 - 5.0 * cosio2
        con41 = -con42 - cosio2 - cosio2
        posq = po * po
        rp = ao * (1.0 - ecco)

        epoch_days_1949 = self.epoch_jd - 2433281.5
        if self.afspc:
            ts70 = epoch_days_1949 - 7305.0
            ids70 = floor(ts70 + 1.0e-8)
            tfrac = ts70 - ids70
            c1 = 1.72027916940703639e-2
            thgr70 = 1.7321343856509374
            fk5r = 5.07551419432269442e-15
            gsto = (thgr70 + c1 * ids70 + (c1 + TWOPI) * tfrac + ts70 * ts70 * fk5r) % TWOPI
        else:
            gsto = gstime(self.epoch_jd)

        self.no = no
        self.con41 = con41
        self.method = "n"
        self.error = 0

        if rp < 1.0:
            # Perigee below the Earth's surface at epoch; still allow it to
            # propagate as the original code does, it will fail later if it decays.
            pass

        isimp = 0
        if rp < (220.0 / RADIUS_EARTH_KM + 1.0):
            isimp = 1
        sfour = ss
        qzms24 = qzms2t
        perige = (rp - 1.0) * RADIUS_EARTH_KM

        if perige < 156.0:
            sfour = perige - 78.0
            if perige < 98.0:
                sfour = 20.0
            qzms24temp = (120.0 - sfour) / RADIUS_EARTH_KM
            qzms24 = qzms24temp**4
            sfour = sfour / RADIUS_EARTH_KM + 1.0

        pinvsq = 1.0 / posq
        tsi = 1.0 / (ao - sfour)
        eta = ao * ecco * tsi
        etasq = eta * eta
        eeta = ecco * eta
        psisq = fabs(1.0 - etasq)
        coef = qzms24 * tsi**4
        coef1 = coef / psisq**3.5
        cc2 = (
            coef1
            * no
            * (
                ao * (1.0 + 1.5 * etasq + eeta * (4.0 + etasq))
                + 0.375 * J2 * tsi / psisq * con41 * (8.0 + 3.0 * etasq * (8.0 + etasq))
            )
        )
        cc1 = bstar * cc2
        cc3 = 0.0
        if ecco > 1.0e-4:
            cc3 = -2.0 * coef * tsi * J3OJ2 * no * sinio / ecco
        x1mth2 = 1.0 - cosio2
        cc4 = (
            2.0
            * no
            * coef1
            * ao
            * omeosq
            * (
                eta * (2.0 + 0.5 * etasq)
                + ecco * (0.5 + 2.0 * etasq)
                - J2
                * tsi
                / (ao * psisq)
                * (
                    -3.0 * con41 * (1.0 - 2.0 * eeta + etasq * (1.5 - 0.5 * eeta))
                    + 0.75 * x1mth2 * (2.0 * etasq - eeta * (1.0 + etasq)) * cos(2.0 * argpo)
                )
            )
        )
        cc5 = 2.0 * coef1 * ao * omeosq * (1.0 + 2.75 * (etasq + eeta) + eeta * etasq)
        cosio4 = cosio2 * cosio2
        temp1 = 1.5 * J2 * pinvsq * no
        temp2 = 0.5 * temp1 * J2 * pinvsq
        temp3 = -0.46875 * J4 * pinvsq * pinvsq * no
        mdot = (
            no
            + 0.5 * temp1 * rteosq * con41
            + 0.0625 * temp2 * rteosq * (13.0 - 78.0 * cosio2 + 137.0 * cosio4)
        )
        argpdot = (
            -0.5 * temp1 * con42
            + 0.0625 * temp2 * (7.0 - 114.0 * cosio2 + 395.0 * cosio4)
            + temp3 * (3.0 - 36.0 * cosio2 + 49.0 * cosio4)
        )
        xhdot1 = -temp1 * cosio
        nodedot = xhdot1 + (0.5 * temp2 * (4.0 - 19.0 * cosio2) + 2.0 * temp3 * (3.0 - 7.0 * cosio2)) * cosio
        xpidot = argpdot + nodedot
        omgcof = bstar * cc3 * cos(argpo)
        xmcof = 0.0
        if ecco > 1.0e-4:
            xmcof = -X2O3 * coef * bstar / eeta
        nodecf = 3.5 * omeosq * xhdot1 * cc1
        t2cof = 1.5 * cc1
        if fabs(cosio + 1.0) > 1.5e-12:
            xlcof = -0.25 * J3OJ2 * sinio * (3.0 + 5.0 * cosio) / (1.0 + cosio)
        else:
            xlcof = -0.25 * J3OJ2 * sinio * (3.0 + 5.0 * cosio) / temp4
        aycof = -0.5 * J3OJ2 * sinio
        delmo = (1.0 + eta * cos(mo)) ** 3
        sinmao = sin(mo)
        x7thm1 = 7.0 * cosio2 - 1.0

        # store everything the propagator needs
        self.isimp = isimp
        self.aycof = aycof
        self.cc1 = cc1
        self.cc4 = cc4
        self.cc5 = cc5
        self.delmo = delmo
        self.eta = eta
        self.argpdot = argpdot
        self.omgcof = omgcof
        self.sinmao = sinmao
        self.t2cof = t2cof
        self.xlcof = xlcof
        self.x1mth2 = x1mth2
        self.x7thm1 = x7thm1
        self.mdot = mdot
        self.nodedot = nodedot
        self.xmcof = xmcof
        self.nodecf = nodecf
        self.gsto = gsto

        # ---- deep-space initialisation -----------------------------------
        if TWOPI / no >= 225.0:
            self.method = "d"
            self.isimp = 1
            self._deep_init(xpidot)
        else:
            self.d2 = self.d3 = self.d4 = 0.0
            self.t3cof = self.t4cof = self.t5cof = 0.0
        if self.isimp != 1:
            cc1sq = cc1 * cc1
            d2 = 4.0 * ao * tsi * cc1sq
            temp = d2 * tsi * cc1 / 3.0
            d3 = (17.0 * ao + sfour) * temp
            d4 = 0.5 * temp * ao * tsi * (221.0 * ao + 31.0 * sfour) * cc1
            self.d2, self.d3, self.d4 = d2, d3, d4
            self.t3cof = d2 + 2.0 * cc1sq
            self.t4cof = 0.25 * (3.0 * d3 + cc1 * (12.0 * d2 + 10.0 * cc1sq))
            self.t5cof = 0.2 * (3.0 * d4 + 12.0 * cc1 * d3 + 6.0 * d2 * d2 + 15.0 * cc1sq * (2.0 * d2 + cc1sq))

    # ------------------------------------------------- deep-space helpers
    def _deep_init(self, xpidot: float) -> None:
        """dscom + dsinit from the reference implementation."""
        ecco = self.ecco
        argpo = self.argpo
        inclo = self.inclo
        nodeo = self.nodeo
        mo = self.mo
        nm = self.no
        em = ecco
        epoch = self.epoch_jd - 2433281.5
        tc = 0.0

        zes = 0.01675
        zel = 0.05490
        c1ss = 2.9864797e-6
        c1l = 4.7968065e-7
        zsinis = 0.39785416
        zcosis = 0.91744867
        zcosgs = 0.1945905
        zsings = -0.98088458

        snodm = sin(nodeo)
        cnodm = cos(nodeo)
        sinomm = sin(argpo)
        cosomm = cos(argpo)
        sinim = sin(inclo)
        cosim = cos(inclo)
        emsq = em * em
        betasq = 1.0 - emsq
        rtemsq = sqrt(betasq)

        day = epoch + 18261.5 + tc / 1440.0
        xnodce = (4.5236020 - 9.2422029e-4 * day) % TWOPI
        stem = sin(xnodce)
        ctem = cos(xnodce)
        zcosil = 0.91375164 - 0.03568096 * ctem
        zsinil = sqrt(1.0 - zcosil * zcosil)
        zsinhl = 0.089683511 * stem / zsinil
        zcoshl = sqrt(1.0 - zsinhl * zsinhl)
        gam = 5.8351514 + 0.0019443680 * day
        zx = 0.39785416 * stem / zsinil
        zy = zcoshl * ctem + 0.91744867 * zsinhl * stem
        zx = atan2(zx, zy)
        zx = gam + zx - xnodce
        zcosgl = cos(zx)
        zsingl = sin(zx)

        zcosg = zcosgs
        zsing = zsings
        zcosi = zcosis
        zsini = zsinis
        zcosh = cnodm
        zsinh = snodm
        cc = c1ss
        xnoi = 1.0 / nm

        for lsflg in (1, 2):
            a1 = zcosg * zcosh + zsing * zcosi * zsinh
            a3 = -zsing * zcosh + zcosg * zcosi * zsinh
            a7 = -zcosg * zsinh + zsing * zcosi * zcosh
            a8 = zsing * zsini
            a9 = zsing * zsinh + zcosg * zcosi * zcosh
            a10 = zcosg * zsini
            a2 = cosim * a7 + sinim * a8
            a4 = cosim * a9 + sinim * a10
            a5 = -sinim * a7 + cosim * a8
            a6 = -sinim * a9 + cosim * a10

            x1 = a1 * cosomm + a2 * sinomm
            x2 = a3 * cosomm + a4 * sinomm
            x3 = -a1 * sinomm + a2 * cosomm
            x4 = -a3 * sinomm + a4 * cosomm
            x5 = a5 * sinomm
            x6 = a6 * sinomm
            x7 = a5 * cosomm
            x8 = a6 * cosomm

            z31 = 12.0 * x1 * x1 - 3.0 * x3 * x3
            z32 = 24.0 * x1 * x2 - 6.0 * x3 * x4
            z33 = 12.0 * x2 * x2 - 3.0 * x4 * x4
            z1 = 3.0 * (a1 * a1 + a2 * a2) + z31 * emsq
            z2 = 6.0 * (a1 * a3 + a2 * a4) + z32 * emsq
            z3 = 3.0 * (a3 * a3 + a4 * a4) + z33 * emsq
            z11 = -6.0 * a1 * a5 + emsq * (-24.0 * x1 * x7 - 6.0 * x3 * x5)
            z12 = -6.0 * (a1 * a6 + a3 * a5) + emsq * (-24.0 * (x2 * x7 + x1 * x8) - 6.0 * (x3 * x6 + x4 * x5))
            z13 = -6.0 * a3 * a6 + emsq * (-24.0 * x2 * x8 - 6.0 * x4 * x6)
            z21 = 6.0 * a2 * a5 + emsq * (24.0 * x1 * x5 - 6.0 * x3 * x7)
            z22 = 6.0 * (a4 * a5 + a2 * a6) + emsq * (24.0 * (x2 * x5 + x1 * x6) - 6.0 * (x4 * x7 + x3 * x8))
            z23 = 6.0 * a4 * a6 + emsq * (24.0 * x2 * x6 - 6.0 * x4 * x8)
            z1 = z1 + z1 + betasq * z31
            z2 = z2 + z2 + betasq * z32
            z3 = z3 + z3 + betasq * z33
            s3 = cc * xnoi
            s2 = -0.5 * s3 / rtemsq
            s4 = s3 * rtemsq
            s1 = -15.0 * em * s4
            s5 = x1 * x3 + x2 * x4
            s6 = x2 * x3 + x1 * x4
            s7 = x2 * x4 - x1 * x3

            if lsflg == 1:
                ss1, ss2, ss3, ss4, ss5, ss6, ss7 = s1, s2, s3, s4, s5, s6, s7
                sz1, sz2, sz3 = z1, z2, z3
                sz11, sz12, sz13 = z11, z12, z13
                sz21, sz22, sz23 = z21, z22, z23
                sz31, sz32, sz33 = z31, z32, z33
                zcosg = zcosgl
                zsing = zsingl
                zcosi = zcosil
                zsini = zsinil
                zcosh = zcoshl * cnodm + zsinhl * snodm
                zsinh = snodm * zcoshl - cnodm * zsinhl
                cc = c1l

        zmol = (4.7199672 + 0.22997150 * day - gam) % TWOPI
        zmos = (6.2565837 + 0.017201977 * day) % TWOPI

        # solar terms
        self.se2 = 2.0 * ss1 * ss6
        self.se3 = 2.0 * ss1 * ss7
        self.si2 = 2.0 * ss2 * sz12
        self.si3 = 2.0 * ss2 * (sz13 - sz11)
        self.sl2 = -2.0 * ss3 * sz2
        self.sl3 = -2.0 * ss3 * (sz3 - sz1)
        self.sl4 = -2.0 * ss3 * (-21.0 - 9.0 * emsq) * zes
        self.sgh2 = 2.0 * ss4 * sz32
        self.sgh3 = 2.0 * ss4 * (sz33 - sz31)
        self.sgh4 = -18.0 * ss4 * zes
        self.sh2 = -2.0 * ss2 * sz22
        self.sh3 = -2.0 * ss2 * (sz23 - sz21)
        # lunar terms
        self.ee2 = 2.0 * s1 * s6
        self.e3 = 2.0 * s1 * s7
        self.xi2 = 2.0 * s2 * z12
        self.xi3 = 2.0 * s2 * (z13 - z11)
        self.xl2 = -2.0 * s3 * z2
        self.xl3 = -2.0 * s3 * (z3 - z1)
        self.xl4 = -2.0 * s3 * (-21.0 - 9.0 * emsq) * zel
        self.xgh2 = 2.0 * s4 * z32
        self.xgh3 = 2.0 * s4 * (z33 - z31)
        self.xgh4 = -18.0 * s4 * zel
        self.xh2 = -2.0 * s2 * z22
        self.xh3 = -2.0 * s2 * (z23 - z21)
        self.zmol = zmol
        self.zmos = zmos
        # epoch periodics are not subtracted (mean elements already are "mean")
        self.peo = self.pinco = self.plo = self.pgho = self.pho = 0.0

        # ------------------------------ dsinit ----------------------------
        q22 = 1.7891679e-6
        q31 = 2.1460748e-6
        q33 = 2.2123015e-7
        root22 = 1.7891679e-6
        root44 = 7.3636953e-9
        root54 = 2.1765803e-9
        rptim = 4.37526908801129966e-3
        root32 = 3.7393792e-7
        root52 = 1.1428639e-7
        znl = 1.5835218e-4
        zns = 1.19459e-5

        irez = 0
        if 0.0034906585 < nm < 0.0052359877:
            irez = 1
        if 8.26e-3 <= nm <= 9.24e-3 and em >= 0.5:
            irez = 2

        ses = ss1 * zns * ss5
        sis = ss2 * zns * (sz11 + sz13)
        sls = -zns * ss3 * (sz1 + sz3 - 14.0 - 6.0 * emsq)
        sghs = ss4 * zns * (sz31 + sz33 - 6.0)
        shs = -zns * ss2 * (sz21 + sz23)
        if inclo < 5.2359877e-2 or inclo > pi - 5.2359877e-2:
            shs = 0.0
        if sinim != 0.0:
            shs = shs / sinim
        sgs = sghs - cosim * shs

        dedt = ses + s1 * znl * s5
        didt = sis + s2 * znl * (z11 + z13)
        dmdt = sls - znl * s3 * (z1 + z3 - 14.0 - 6.0 * emsq)
        sghl = s4 * znl * (z31 + z33 - 6.0)
        shll = -znl * s2 * (z21 + z23)
        if inclo < 5.2359877e-2 or inclo > pi - 5.2359877e-2:
            shll = 0.0
        domdt = sgs + sghl
        dnodt = shs
        if sinim != 0.0:
            domdt = domdt - cosim / sinim * shll
            dnodt = dnodt + shll / sinim

        self.dedt, self.didt, self.dmdt = dedt, didt, dmdt
        self.domdt, self.dnodt = domdt, dnodt
        self.irez = irez
        self.atime = 0.0
        self.d2201 = self.d2211 = self.d3210 = self.d3222 = 0.0
        self.d4410 = self.d4422 = self.d5220 = self.d5232 = 0.0
        self.d5421 = self.d5433 = 0.0
        self.del1 = self.del2 = self.del3 = 0.0
        self.xfact = self.xlamo = 0.0

        theta = (self.gsto + tc * rptim) % TWOPI
        if irez != 0:
            aonv = (nm / XKE) ** X2O3
            if irez == 2:
                cosisq = cosim * cosim
                emo = em
                em = ecco
                emsqo = emsq
                emsq = ecco * ecco
                eoc = em * emsq
                g201 = -0.306 - (em - 0.64) * 0.440
                if em <= 0.65:
                    g211 = 3.616 - 13.2470 * em + 16.2900 * emsq
                    g310 = -19.302 + 117.3900 * em - 228.4190 * emsq + 156.5910 * eoc
                    g322 = -18.9068 + 109.7927 * em - 214.6334 * emsq + 146.5816 * eoc
                    g410 = -41.122 + 242.6940 * em - 471.0940 * emsq + 313.9530 * eoc
                    g422 = -146.407 + 841.8800 * em - 1629.014 * emsq + 1083.4350 * eoc
                    g520 = -532.114 + 3017.977 * em - 5740.032 * emsq + 3708.2760 * eoc
                else:
                    g211 = -72.099 + 331.819 * em - 508.738 * emsq + 266.724 * eoc
                    g310 = -346.844 + 1582.851 * em - 2415.925 * emsq + 1246.113 * eoc
                    g322 = -342.585 + 1554.908 * em - 2366.899 * emsq + 1215.972 * eoc
                    g410 = -1052.797 + 4758.686 * em - 7193.992 * emsq + 3651.957 * eoc
                    g422 = -3581.690 + 16178.110 * em - 24462.770 * emsq + 12422.520 * eoc
                    if em > 0.715:
                        g520 = -5149.66 + 29936.92 * em - 54087.36 * emsq + 31324.56 * eoc
                    else:
                        g520 = 1464.74 - 4664.75 * em + 3763.64 * emsq
                if em < 0.7:
                    g533 = -919.22770 + 4988.6100 * em - 9064.7700 * emsq + 5542.21 * eoc
                    g521 = -822.71072 + 4568.6173 * em - 8491.4146 * emsq + 5337.524 * eoc
                    g532 = -853.66600 + 4690.2500 * em - 8624.7700 * emsq + 5341.4 * eoc
                else:
                    g533 = -37995.780 + 161616.52 * em - 229838.20 * emsq + 109377.94 * eoc
                    g521 = -51752.104 + 218913.95 * em - 309468.16 * emsq + 146349.42 * eoc
                    g532 = -40023.880 + 170470.89 * em - 242699.48 * emsq + 115605.82 * eoc

                sini2 = sinim * sinim
                f220 = 0.75 * (1.0 + 2.0 * cosim + cosisq)
                f221 = 1.5 * sini2
                f321 = 1.875 * sinim * (1.0 - 2.0 * cosim - 3.0 * cosisq)
                f322 = -1.875 * sinim * (1.0 + 2.0 * cosim - 3.0 * cosisq)
                f441 = 35.0 * sini2 * f220
                f442 = 39.3750 * sini2 * sini2
                f522 = 9.84375 * sinim * (
                    sini2 * (1.0 - 2.0 * cosim - 5.0 * cosisq) + 0.33333333 * (-2.0 + 4.0 * cosim + 6.0 * cosisq)
                )
                f523 = sinim * (
                    4.92187512 * sini2 * (-2.0 - 4.0 * cosim + 10.0 * cosisq)
                    + 6.56250012 * (1.0 + 2.0 * cosim - 3.0 * cosisq)
                )
                f542 = 29.53125 * sinim * (2.0 - 8.0 * cosim + cosisq * (-12.0 + 8.0 * cosim + 10.0 * cosisq))
                f543 = 29.53125 * sinim * (-2.0 - 8.0 * cosim + cosisq * (12.0 + 8.0 * cosim - 10.0 * cosisq))
                xno2 = nm * nm
                ainv2 = aonv * aonv
                temp1 = 3.0 * xno2 * ainv2
                temp = temp1 * root22
                self.d2201 = temp * f220 * g201
                self.d2211 = temp * f221 * g211
                temp1 = temp1 * aonv
                temp = temp1 * root32
                self.d3210 = temp * f321 * g310
                self.d3222 = temp * f322 * g322
                temp1 = temp1 * aonv
                temp = 2.0 * temp1 * root44
                self.d4410 = temp * f441 * g410
                self.d4422 = temp * f442 * g422
                temp1 = temp1 * aonv
                temp = temp1 * root52
                self.d5220 = temp * f522 * g520
                self.d5232 = temp * f523 * g532
                temp = 2.0 * temp1 * root54
                self.d5421 = temp * f542 * g521
                self.d5433 = temp * f543 * g533
                self.xlamo = (mo + nodeo + nodeo - theta - theta) % TWOPI
                self.xfact = self.mdot + dmdt + 2.0 * (self.nodedot + dnodt - rptim) - self.no
                em = emo
                emsq = emsqo
            if irez == 1:
                g200 = 1.0 + emsq * (-2.5 + 0.8125 * emsq)
                g310 = 1.0 + 2.0 * emsq
                g300 = 1.0 + emsq * (-6.0 + 6.60937 * emsq)
                f220 = 0.75 * (1.0 + cosim) * (1.0 + cosim)
                f311 = 0.9375 * sinim * sinim * (1.0 + 3.0 * cosim) - 0.75 * (1.0 + cosim)
                f330 = 1.0 + cosim
                f330 = 1.875 * f330 * f330 * f330
                del1 = 3.0 * nm * nm * aonv * aonv
                self.del2 = 2.0 * del1 * f220 * g200 * q22
                self.del3 = 3.0 * del1 * f330 * g300 * q33 * aonv
                self.del1 = del1 * f311 * g310 * q31 * aonv
                self.xlamo = (mo + nodeo + argpo - theta) % TWOPI
                self.xfact = self.mdot + xpidot - rptim + dmdt + domdt + dnodt - self.no
            self.xli = self.xlamo
            self.xni = self.no
            self.atime = 0.0

    def _dspace(self, t, em, argpm, inclm, mm, nodem, nm):
        """Deep-space secular and resonance effects at time t (minutes)."""
        fasx2 = 0.13130908
        fasx4 = 2.8843198
        fasx6 = 0.37448087
        g22 = 5.7686396
        g32 = 0.95240898
        g44 = 1.8014998
        g52 = 1.0508330
        g54 = 4.4108898
        rptim = 4.37526908801129966e-3
        stepp = 720.0
        stepn = -720.0
        step2 = 259200.0

        irez = self.irez
        theta = (self.gsto + t * rptim) % TWOPI
        em = em + self.dedt * t
        inclm = inclm + self.didt * t
        argpm = argpm + self.domdt * t
        nodem = nodem + self.dnodt * t
        mm = mm + self.dmdt * t

        ft = 0.0
        no = self.no
        if irez != 0:
            atime = self.atime
            xni = self.xni
            xli = self.xli
            if atime == 0.0 or t * atime <= 0.0 or fabs(t) < fabs(atime):
                atime = 0.0
                xni = no
                xli = self.xlamo
            delt = stepp if t > 0.0 else stepn
            xndt = xnddt = xldot = 0.0
            while True:
                if irez != 2:
                    xndt = (
                        self.del1 * sin(xli - fasx2)
                        + self.del2 * sin(2.0 * (xli - fasx4))
                        + self.del3 * sin(3.0 * (xli - fasx6))
                    )
                    xldot = xni + self.xfact
                    xnddt = (
                        self.del1 * cos(xli - fasx2)
                        + 2.0 * self.del2 * cos(2.0 * (xli - fasx4))
                        + 3.0 * self.del3 * cos(3.0 * (xli - fasx6))
                    )
                    xnddt = xnddt * xldot
                else:
                    xomi = self.argpo + self.argpdot * atime
                    x2omi = xomi + xomi
                    x2li = xli + xli
                    xndt = (
                        self.d2201 * sin(x2omi + xli - g22)
                        + self.d2211 * sin(xli - g22)
                        + self.d3210 * sin(xomi + xli - g32)
                        + self.d3222 * sin(-xomi + xli - g32)
                        + self.d4410 * sin(x2omi + x2li - g44)
                        + self.d4422 * sin(x2li - g44)
                        + self.d5220 * sin(xomi + xli - g52)
                        + self.d5232 * sin(-xomi + xli - g52)
                        + self.d5421 * sin(xomi + x2li - g54)
                        + self.d5433 * sin(-xomi + x2li - g54)
                    )
                    xldot = xni + self.xfact
                    xnddt = (
                        self.d2201 * cos(x2omi + xli - g22)
                        + self.d2211 * cos(xli - g22)
                        + self.d3210 * cos(xomi + xli - g32)
                        + self.d3222 * cos(-xomi + xli - g32)
                        + self.d5220 * cos(xomi + xli - g52)
                        + self.d5232 * cos(-xomi + xli - g52)
                        + 2.0
                        * (
                            self.d4410 * cos(x2omi + x2li - g44)
                            + self.d4422 * cos(x2li - g44)
                            + self.d5421 * cos(xomi + x2li - g54)
                            + self.d5433 * cos(-xomi + x2li - g54)
                        )
                    )
                    xnddt = xnddt * xldot
                if fabs(t - atime) >= stepp:
                    xli = xli + xldot * delt + xndt * step2
                    xni = xni + xndt * delt + xnddt * step2
                    atime = atime + delt
                else:
                    ft = t - atime
                    break
            self.atime, self.xni, self.xli = atime, xni, xli
            nm = xni + xndt * ft + xnddt * ft * ft * 0.5
            xl = xli + xldot * ft + xndt * ft * ft * 0.5
            if irez != 1:
                mm = xl - 2.0 * nodem + 2.0 * theta
            else:
                mm = xl - nodem - argpm + theta
            dndt = nm - no
            nm = no + dndt
        return em, argpm, inclm, mm, nodem, nm

    def _dpper(self, t, ep, inclp, nodep, argpp, mp):
        """Lunar-solar periodic perturbations (non-initial call)."""
        zns = 1.19459e-5
        zes = 0.01675
        znl = 1.5835218e-4
        zel = 0.05490

        zm = self.zmos + zns * t
        zf = zm + 2.0 * zes * sin(zm)
        sinzf = sin(zf)
        f2 = 0.5 * sinzf * sinzf - 0.25
        f3 = -0.5 * sinzf * cos(zf)
        ses = self.se2 * f2 + self.se3 * f3
        sis = self.si2 * f2 + self.si3 * f3
        sls = self.sl2 * f2 + self.sl3 * f3 + self.sl4 * sinzf
        sghs = self.sgh2 * f2 + self.sgh3 * f3 + self.sgh4 * sinzf
        shs = self.sh2 * f2 + self.sh3 * f3

        zm = self.zmol + znl * t
        zf = zm + 2.0 * zel * sin(zm)
        sinzf = sin(zf)
        f2 = 0.5 * sinzf * sinzf - 0.25
        f3 = -0.5 * sinzf * cos(zf)
        sel = self.ee2 * f2 + self.e3 * f3
        sil = self.xi2 * f2 + self.xi3 * f3
        sll = self.xl2 * f2 + self.xl3 * f3 + self.xl4 * sinzf
        sghl = self.xgh2 * f2 + self.xgh3 * f3 + self.xgh4 * sinzf
        shll = self.xh2 * f2 + self.xh3 * f3

        pe = ses + sel - self.peo
        pinc = sis + sil - self.pinco
        pl = sls + sll - self.plo
        pgh = sghs + sghl - self.pgho
        ph = shs + shll - self.pho

        inclp = inclp + pinc
        ep = ep + pe
        sinip = sin(inclp)
        cosip = cos(inclp)

        if inclp >= 0.2:
            ph = ph / sinip
            pgh = pgh - cosip * ph
            argpp = argpp + pgh
            nodep = nodep + ph
            mp = mp + pl
        else:
            # Lyddane modification for low inclinations
            sinop = sin(nodep)
            cosop = cos(nodep)
            alfdp = sinip * sinop
            betdp = sinip * cosop
            dalf = ph * cosop + pinc * cosip * sinop
            dbet = -ph * sinop + pinc * cosip * cosop
            alfdp = alfdp + dalf
            betdp = betdp + dbet
            if self.afspc:
                nodep = nodep % TWOPI
            else:
                nodep = fmod(nodep, TWOPI)
            xls = mp + argpp + cosip * nodep
            dls = pl + pgh - pinc * nodep * sinip
            xls = xls + dls
            xnoh = nodep
            nodep = atan2(alfdp, betdp)
            if self.afspc and nodep < 0.0:
                nodep += TWOPI
            if fabs(xnoh - nodep) > pi:
                if nodep < xnoh:
                    nodep += TWOPI
                else:
                    nodep -= TWOPI
            mp = mp + pl
            argpp = xls - mp - cosip * nodep
        return ep, inclp, nodep, argpp, mp

    # ------------------------------------------------------------ propagate
    def propagate(self, tsince_min: float):
        """Return ``(r_km, v_km_s)`` in TEME at *tsince_min* minutes from epoch."""
        t = tsince_min
        xmdf = self.mo + self.mdot * t
        argpdf = self.argpo + self.argpdot * t
        nodedf = self.nodeo + self.nodedot * t
        argpm = argpdf
        mm = xmdf
        t2 = t * t
        nodem = nodedf + self.nodecf * t2
        tempa = 1.0 - self.cc1 * t
        tempe = self.bstar * self.cc4 * t
        templ = self.t2cof * t2

        if self.isimp != 1:
            delomg = self.omgcof * t
            delmtemp = 1.0 + self.eta * cos(xmdf)
            delm = self.xmcof * (delmtemp * delmtemp * delmtemp - self.delmo)
            temp = delomg + delm
            mm = xmdf + temp
            argpm = argpdf - temp
            t3 = t2 * t
            t4 = t3 * t
            tempa = tempa - self.d2 * t2 - self.d3 * t3 - self.d4 * t4
            tempe = tempe + self.bstar * self.cc5 * (sin(mm) - self.sinmao)
            templ = templ + self.t3cof * t3 + t4 * (self.t4cof + t * self.t5cof)

        nm = self.no
        em = self.ecco
        inclm = self.inclo
        if self.method == "d":
            em, argpm, inclm, mm, nodem, nm = self._dspace(t, em, argpm, inclm, mm, nodem, nm)

        if nm <= 0.0:
            raise SGP4Error(2, _ERRORS[2])

        am = (XKE / nm) ** X2O3 * tempa * tempa
        nm = XKE / (am**1.5)
        em = em - tempe

        if em >= 1.0 or em < -0.001:
            raise SGP4Error(1, _ERRORS[1])
        if em < 1.0e-6:
            em = 1.0e-6
        mm = mm + self.no * templ
        xlm = mm + argpm + nodem

        # C-style fmod (sign preserving) on purpose: the Lyddane branch of the
        # reference code uses these angles non-periodically.
        nodem = fmod(nodem, TWOPI)
        argpm = fmod(argpm, TWOPI)
        xlm = fmod(xlm, TWOPI)
        mm = fmod(xlm - argpm - nodem, TWOPI)

        sinim = sin(inclm)
        cosim = cos(inclm)

        ep = em
        xincp = inclm
        argpp = argpm
        nodep = nodem
        mp = mm
        sinip = sinim
        cosip = cosim
        aycof = self.aycof
        xlcof = self.xlcof
        if self.method == "d":
            ep, xincp, nodep, argpp, mp = self._dpper(t, ep, xincp, nodep, argpp, mp)
            if xincp < 0.0:
                xincp = -xincp
                nodep = nodep + pi
                argpp = argpp - pi
            if ep < 0.0 or ep > 1.0:
                raise SGP4Error(3, _ERRORS[3])
            sinip = sin(xincp)
            cosip = cos(xincp)
            aycof = -0.5 * J3OJ2 * sinip
            if fabs(cosip + 1.0) > 1.5e-12:
                xlcof = -0.25 * J3OJ2 * sinip * (3.0 + 5.0 * cosip) / (1.0 + cosip)
            else:
                xlcof = -0.25 * J3OJ2 * sinip * (3.0 + 5.0 * cosip) / 1.5e-12

        axnl = ep * cos(argpp)
        temp = 1.0 / (am * (1.0 - ep * ep))
        aynl = ep * sin(argpp) + temp * aycof
        xl = mp + argpp + nodep + temp * xlcof * axnl

        u = fmod(xl - nodep, TWOPI)
        eo1 = u
        tem5 = 9999.9
        ktr = 1
        sineo1 = coseo1 = 0.0
        while fabs(tem5) >= 1.0e-12 and ktr <= 10:
            sineo1 = sin(eo1)
            coseo1 = cos(eo1)
            tem5 = 1.0 - coseo1 * axnl - sineo1 * aynl
            tem5 = (u - aynl * coseo1 + axnl * sineo1 - eo1) / tem5
            if fabs(tem5) >= 0.95:
                tem5 = 0.95 if tem5 > 0.0 else -0.95
            eo1 = eo1 + tem5
            ktr += 1

        ecose = axnl * coseo1 + aynl * sineo1
        esine = axnl * sineo1 - aynl * coseo1
        el2 = axnl * axnl + aynl * aynl
        pl = am * (1.0 - el2)
        if pl < 0.0:
            raise SGP4Error(4, _ERRORS[4])

        rl = am * (1.0 - ecose)
        rdotl = sqrt(am) * esine / rl
        rvdotl = sqrt(pl) / rl
        betal = sqrt(1.0 - el2)
        temp = esine / (1.0 + betal)
        sinu = am / rl * (sineo1 - aynl - axnl * temp)
        cosu = am / rl * (coseo1 - axnl + aynl * temp)
        su = atan2(sinu, cosu)
        sin2u = (cosu + cosu) * sinu
        cos2u = 1.0 - 2.0 * sinu * sinu
        temp = 1.0 / pl
        temp1 = 0.5 * J2 * temp
        temp2 = temp1 * temp

        if self.method == "d":
            cosisq = cosip * cosip
            con41 = 3.0 * cosisq - 1.0
            x1mth2 = 1.0 - cosisq
            x7thm1 = 7.0 * cosisq - 1.0
        else:
            con41 = self.con41
            x1mth2 = self.x1mth2
            x7thm1 = self.x7thm1

        mrt = rl * (1.0 - 1.5 * temp2 * betal * con41) + 0.5 * temp1 * x1mth2 * cos2u
        su = su - 0.25 * temp2 * x7thm1 * sin2u
        xnode = nodep + 1.5 * temp2 * cosip * sin2u
        xinc = xincp + 1.5 * temp2 * cosip * sinip * cos2u
        mvt = rdotl - nm * temp1 * x1mth2 * sin2u / XKE
        rvdot = rvdotl + nm * temp1 * (x1mth2 * cos2u + 1.5 * con41) / XKE

        sinsu = sin(su)
        cossu = cos(su)
        snod = sin(xnode)
        cnod = cos(xnode)
        sini = sin(xinc)
        cosi = cos(xinc)
        xmx = -snod * cosi
        xmy = cnod * cosi
        ux = xmx * sinsu + cnod * cossu
        uy = xmy * sinsu + snod * cossu
        uz = sini * sinsu
        vx = xmx * cossu - cnod * sinsu
        vy = xmy * cossu - snod * sinsu
        vz = sini * cossu

        mr = mrt * RADIUS_EARTH_KM
        r = (mr * ux, mr * uy, mr * uz)
        v = (
            (mvt * ux + rvdot * vx) * VKMPERSEC,
            (mvt * uy + rvdot * vy) * VKMPERSEC,
            (mvt * uz + rvdot * vz) * VKMPERSEC,
        )
        if mrt < 1.0:
            raise SGP4Error(6, _ERRORS[6])
        return r, v

    def propagate_jd(self, jd: float):
        """Propagate to an absolute Julian date (UTC)."""
        return self.propagate((jd - self.epoch_jd) * 1440.0)
