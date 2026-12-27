! Direct driver of the unmodified FLEXPART 11.2 unstable and convective boundary-layer routines (#63).
!
! It contains no PBL, closure or time-step formula. Each section calls an original routine with
! prescribed arguments and module state and prints the binary32 words that it returns.
!
!   P  getfields_mod::calcpar: u*, 1/L, w* and mixing height of one column for each grid cell.
!      calcpar is private. The launcher makes its symbol visible in a copy of the verified object.
!   F  pbl_profile_mod::pbl_profile: stress and heat flux when a file has no flux data.
!   C  cbl_mod::cbl: drift and diffusion of the skewed closure, after hanna for sigw and tlw.
!   R  cbl_mod::reinit_particle with prescribed random numbers.
!   I  cbl_mod::init_cbl_vel for a seed, with the two random numbers that it draws.
!   T  turbulence_mod::turbulence_pbl. Substep k is a call with ifine = k and dt = k*dtf (#500).
!   A  advance_mod::advance for one local step: the next time step idt.
!   O  readoptions_mod::readcommand: CTL, IFINE and LSYNCTIME with CBLFLAG.
!
!   convective-oracle <input> <output> [column that must fail]
program convective_oracle
  use par_mod, only: dp
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use class_gribfile_mod, only: GRIBFILE_CENTRE_ECMWF
  use windfields_mod
  use getfields_mod, only: alloc_getfields, uuh, vvh
  use pbl_profile_mod, only: pbl_profile
  use cbl_mod, only: cbl, reinit_particle, init_cbl_vel
  use random_mod, only: alloc_random, gasdev_iset, ran3, gasdev
  use interpol_mod, only: alloc_interpol
  use particle_mod, only: part, set_z
  use advance_mod, only: advance
  use readoptions_mod, only: readcommand
  use turbulence_mod, only: hanna, turbulence_pbl, ust, wst, ol, h, zeta, sigw, dsigwdz, tlw
  implicit none
  interface
    subroutine calcpar(n) bind(c, name='__getfields_mod_MOD_calcpar')
      integer :: n
    end subroutine calcpar
  end interface
  integer :: in, out
  logical :: only_failure
  character(len=512) :: argument

  call get_command_argument(1, argument); open(newunit=in, file=trim(argument), status='old')
  call get_command_argument(2, argument); open(newunit=out, file=trim(argument), status='new')
  only_failure=command_argument_count()==3
  call section_columns
  if (only_failure) error stop 'the original accepted the column'
  call section_flux_profile
  call section_closure
  call section_reinit
  call section_release
  call section_turbulence
  call section_advance
  call section_options
  close(out)

contains

  subroutine expect(name, count)
    character(len=*), intent(in) :: name
    integer, intent(out) :: count
    character(len=16) :: found
    read(in,*) found, count
    if (trim(found)/=name) error stop 'unexpected input section'
  end subroutine expect

  subroutine section_columns
    integer :: columns, levels, c, k, orography
    real :: stress, flux, excess
    real, allocatable :: a(:), b(:), t(:), q(:), u(:), v(:)
    call expect('P', columns)
    read(in,*) levels, orography
    allocate(a(levels), b(levels), t(levels), q(levels), u(levels), v(levels))
    nxmax=max(columns,2); nymax=2; nx=nxmax; ny=2; nxfield=nx; nxmin1=nx-1; nymin1=1
    nuvzmax=levels; nwzmax=levels; nzmax=levels; nuvz=levels; nwz=levels; nz=levels
    numbnests=0; nxmaxn=0; nymaxn=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; numthreads=1; nspec=1; maxspec=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=45.
    dxconst=1./111200.; dyconst=1./111200.
    DRYDEP=.false.; mdomainfill=0; metdata_format=GRIBFILE_CENTRE_ECMWF
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_getfields
    call alloc_interpol
    call alloc_random(1)
    allocate(nan_count(1), part(1), xmass(1,1))
    lsubgrid=orography
    read(in,*) a
    read(in,*) b
    akz=a; bkz=b; akm=0.; bkm=0.; bkm(1)=1.
    bkm(2)=2.*b(2)-1.                       ! puts the first model level at akz(2), bkz(2)
    do c=1,columns
      read(in,*) ps(c-1,0,1,1), tt2(c-1,0,1,1), td2(c-1,0,1,1), stress, flux, excess
      read(in,*) t
      read(in,*) q
      read(in,*) u
      read(in,*) v
      sfcstress(c-1,:,1,1)=stress; sshf(c-1,:,1,1)=flux; excessoro(c-1,:)=excess
      ps(c-1,1,1,1)=ps(c-1,0,1,1); tt2(c-1,1,1,1)=tt2(c-1,0,1,1); td2(c-1,1,1,1)=td2(c-1,0,1,1)
      do k=1,levels
        tth(c-1,:,k,1)=t(k); qvh(c-1,:,k,1)=q(k); uuh(c-1,:,k)=u(k); vvh(c-1,:,k)=v(k)
      end do
    end do
    call calcpar(1)
    do c=1,columns
      write(out,'(a,1x,i0,4(1x,z8.8))') 'P', c, ustar(c-1,0,1,1), oli(c-1,0,1,1), &
        wstar(c-1,0,1,1), hmix(c-1,0,1,1)
    end do
  end subroutine section_columns

  subroutine section_flux_profile
    integer :: rows, i
    real :: x(7), stress, flux
    call expect('F', rows)
    do i=1,rows
      read(in,*) x
      call pbl_profile(x(1), x(2), x(3), x(4), x(5), x(6), x(7), stress, flux)
      write(out,'(a,1x,i0,2(1x,z8.8))') 'F', i, stress, flux
    end do
  end subroutine section_flux_profile

  ! One closure state: u*, w*, L and h, then the height. zeta as in advance_mod.f90:512.
  subroutine set_state(state, z)
    real, intent(in) :: state(4), z
    ust=state(1); wst=state(2); ol=state(3); h=state(4)
    zeta=z/h
  end subroutine set_state

  subroutine section_closure
    integer :: rows, i, direction, flag
    real :: state(4), z, w, density, gradient, ptot, q, phi, ath, bth
    call expect('C', rows)
    do i=1,rows
      read(in,*) state, z, w, density, gradient, direction
      ldirect=direction
      call set_state(state, z)
      call hanna(z)
      flag=0
      call cbl(w, z, wst, h, density, gradient, sigw, dsigwdz, tlw, ptot, q, phi, ath, bth, ol, flag)
      write(out,'(a,1x,i0,8(1x,z8.8),1x,i0)') 'C', i, sigw, dsigwdz, tlw, ptot, q, phi, ath, bth, flag
    end do
  end subroutine section_closure

  subroutine section_reinit
    integer :: rows, i, direction, draws, nrand
    real :: state(4), z, w
    call expect('R', rows)
    do i=1,rows
      read(in,*) state, z, w, direction, draws
      rannumb=0.; nrand=1
      read(in,*) rannumb(2:1+draws)
      ldirect=direction
      call set_state(state, z)
      call hanna(z)
      call reinit_particle(z, wst, h, sigw, w, nrand, ol)
      write(out,'(a,1x,i0,1x,z8.8,1x,i0)') 'R', i, w, nrand
    end do
  end subroutine section_reinit

  subroutine section_release
    integer :: rows, i, direction, seed, idum
    real :: state(4), z, w, uniform, normal
    call expect('I', rows)
    do i=1,rows
      read(in,*) state, z, direction, seed
      ldirect=direction
      call set_state(state, z)
      call hanna(z)
      idum=-seed; gasdev_iset(0)=0
      uniform=ran3(idum, 0)
      normal=gasdev(idum, 0)
      idum=-seed; gasdev_iset(0)=0          ! the same two numbers again, now for the original
      call init_cbl_vel(idum, z, wst, h, sigw, w, ol, 0)
      write(out,'(a,1x,i0,3(1x,z8.8))') 'I', i, uniform, normal, w
    end do
  end subroutine section_release

  subroutine section_turbulence
    integer :: groups, g, lanes, lane, substeps, steps, step, sub, direction, option, draws, nrand
    real :: dtf, density, gradient, zts
    real, allocatable :: state(:,:), z(:), w(:), eta(:,:)
    integer, allocatable :: icbt(:)
    character(len=32) :: name
    call expect('T', groups)
    do g=1,groups
      read(in,*) name, option, direction, substeps, steps, dtf, density, gradient, lanes, draws
      allocate(state(4,lanes), z(lanes), w(lanes), icbt(lanes), eta(draws,lanes))
      do lane=1,lanes
        read(in,*) state(:,lane), z(lane), w(lane), icbt(lane)
      end do
      turbswitch=.true.; cblflag=option; ldirect=direction
      do step=1,steps
        read(in,*) eta
        do lane=1,lanes
          do sub=1,substeps
            ifine=sub; fine=1./real(sub)
            if (real(sub)*dtf*fine/=dtf) error stop 'substep length is not preserved'
            rannumb(1:3)=0.; rannumb(4:3+draws)=eta(:,lane)
            nan_count=0; nrand=1
            part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=w(lane)
            part(1)%icbt=int(icbt(lane),kind=2)
            call set_z(1, real(z(lane),dp))
            zts=z(lane)
            call set_state(state(:,lane), zts)
            call turbulence_pbl(1, nrand, real(sub)*dtf, zts, density, gradient, 0)
            ! sigw, dsigwdz and tlw are the values that the last substep used.
            write(out,'(a,1x,a,3(1x,i0),2(1x,z8.8),3(1x,i0),3(1x,z8.8))') 'T', trim(name), step, lane, &
              sub, real(part(1)%z), part(1)%turbvel%w, part(1)%icbt, nrand, nan_count(1), sigw, dsigwdz, tlw
          end do
          z(lane)=real(part(1)%z); w(lane)=part(1)%turbvel%w; icbt(lane)=part(1)%icbt
        end do
      end do
      deallocate(state, z, w, icbt, eta)
    end do
  end subroutine section_turbulence

  ! One local step of advance in a uniform field without wind. rannumb is zero.
  subroutine section_advance
    integer :: rows, i, k, option
    real :: state(4), z, w
    call expect('A', rows)
    memind(1)=1; memind(2)=2; memind(3)=1; memtime(1)=0; memtime(2)=3600
    if (.not.allocated(height)) allocate(height(nzmax))
    do k=1,nz
      height(k)=1000.*real(k-1)
    end do
    xmass=1.; density=0.; lsettling=.false.
    lturbulence=1; lmesoscale_turb=.false.; method=1; mintime=1; ctl=1./5.
    uu=0.; vv=0.; ww=0.; tt=280.; rho=1.; drhodz=0.; tropopause=12000.
    turbswitch=.true.; rannumb=0.; ldirect=1
    do i=1,rows
      read(in,*) option, state, z, w, lsynctime, ifine
      cblflag=option; fine=1./real(ifine)
      ustar=state(1); wstar=state(2); oli=1./state(3); hmix=state(4)
      part(1)%xlon=0.25_dp; part(1)%ylat=0.25_dp; part(1)%z=real(z,dp)
      part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=w
      part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
      part(1)%icbt=1_2; part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%settling=0.
      part(1)%npoint=1; part(1)%nclass=1; part(1)%idt=lsynctime
      nan_count=0
      call advance(0, 1, 0)
      write(out,'(a,1x,i0,1x,i0,6(1x,z8.8))') 'A', i, part(1)%idt, real(part(1)%z), part(1)%turbvel%w, &
        ol, sigw, dsigwdz, tlw
    end do
  end subroutine section_advance

  subroutine section_options
    integer :: rows, i, option, sync, fine_steps, unit
    real :: control
    call expect('O', rows)
    path(1)='./'; length(1)=2; path(2)='./'; length(2)=2
    do i=1,rows
      read(in,*) option, control, fine_steps, sync
      open(newunit=unit, file='COMMAND', status='replace')
      write(unit,'(a)') '&COMMAND', ' LDIRECT=1, IBDATE=20240101, IBTIME=0, IEDATE=20240102, IETIME=0,', &
        ' LOUTSTEP=7200, LOUTAVER=7200, LOUTSAMPLE=7200, LCONVECTION=0, LSUBGRID=0, IOUT=1, IFLUX=0,', &
        ' LNETCDFOUT=0,'
      write(unit,'(a,i0,a,f0.4,a,i0,a,i0,a)') ' CBLFLAG=', option, ', CTL=', control, ', IFINE=', &
        fine_steps, ', LSYNCTIME=', sync, ' /'
      close(unit)
      call readcommand
      write(out,'(a,1x,i0,1x,l1,5(1x,i0),2(1x,z8.8))') 'O', i, turbswitch, cblflag, method, mintime, &
        lsynctime, ifine, ctl, fine
    end do
  end subroutine section_options

end program convective_oracle
