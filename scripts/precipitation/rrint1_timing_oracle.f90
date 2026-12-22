program rrint1_timing_oracle
  ! Observe when FLEXPART 11.2 uses each prepared precipitation member (#212).
  ! The original routines read AVAILABLE, detect the format, check the grid, rotate the two
  ! memory slots and interpolate. The driver only selects query times and prints the results.
  ! Query times pass unchanged to getfields and interpol_rain, as timemanager and wetdepo do.
  use par_mod, only: numpf, icmv, dp
  use com_mod, only: path, length, ideltas, ldirect, bdate, nxshift, numbnests, nxmaxn, nymaxn, &
    lsubgrid, lconvection, lnetcdfout, lprecint, DRYDEP, WETDEP, WETBKDEP, numthreads, &
    numthreads_grid, memtime, memind
  use class_gribfile_mod, only: GRIBFILE_CENTRE_ECMWF
  use date_mod, only: juldate
  use readoptions_mod, only: readavailable
  use windfields_mod, only: detectformat, gridcheck_ecmwf, metdata_format, numbwf, nx, ny, &
    wfname, wftime, lsprec, convprec
  use getfields_mod, only: getfields, alloc_getfields
  use interpol_mod, only: find_ngrid, find_grid_indices, find_grid_distances, interpol_rain
  implicit none
  integer, parameter :: level = 1
  character(len=1024) :: input_dir, available, query_path, output_path
  integer :: query_unit, output_unit, date, time, queries, query, itime, nstop, i, j, slot, step
  integer :: held(2), cloud_bottom, cloud_top
  real :: cover, temperature, water
  real, allocatable :: large_scale(:,:), convective(:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, available)
  call get_command_argument(3, query_path)
  call get_command_argument(4, output_path)
  if (len_trim(output_path) == 0) error stop 'usage: <input-dir/> <AVAILABLE> <queries> <output>'

  open(newunit=query_unit, file=trim(query_path), status='old')
  read(query_unit,*) date, time, ideltas, queries
  bdate = juldate(date, time)
  ldirect = sign(1, ideltas)
  path(3) = trim(input_dir)
  length(3) = len_trim(input_dir)
  path(4) = trim(available)
  length(4) = len_trim(available)
  nxshift = 0
  numbnests = 0
  nxmaxn = 0
  nymaxn = 0
  lsubgrid = 0
  lconvection = 0
  lnetcdfout = 1
  numthreads = 1
  numthreads_grid = 1
  DRYDEP = .false.
  WETDEP = .true.
  WETBKDEP = .false.

  call readavailable
  call detectformat
  if (metdata_format /= GRIBFILE_CENTRE_ECMWF) error stop 'not an ECMWF file'
  call gridcheck_ecmwf
  call alloc_getfields

  allocate(large_scale(0:nx-1,0:ny-1), convective(0:nx-1,0:ny-1))
  open(newunit=output_unit, file=trim(output_path), status='new')
  write(output_unit,'(a,4(1x,i0))') 'RUN', numpf, ldirect, nx, ny
  held = huge(held)
  do query = 1, queries
    read(query_unit,*) itime
    call getfields(itime, nstop)
    if (nstop > 1) error stop 'getfields found no fields'
    if (any(memtime(1:2) /= held)) then
      do slot = 1, 2
        do i = 1, numbwf
          if (wftime(i) == memtime(slot)) write(output_unit,'(a,2(1x,i0),1x,a)') &
            'SLOT', slot, memtime(slot), trim(wfname(i))
        end do
        if (any(held == memtime(slot))) cycle  ! rotated, printed when it was read
        do step = 1, numpf
          write(output_unit,'(a,2(1x,i0),*(1x,es14.7))') 'MEMBER', memtime(slot), step, &
            lsprec(0:nx-1,0:ny-1,1,step,memind(slot)), convprec(0:nx-1,0:ny-1,1,step,memind(slot))
        end do
      end do
      held = memtime(1:2)
    endif
    do j = 0, ny-1
      do i = 0, nx-1
        call find_ngrid(real(i), real(j))
        call find_grid_indices(real(i), real(j))
        call find_grid_distances(real(i), real(j))
        call interpol_rain(itime, level, large_scale(i,j), convective(i,j), cover, temperature, &
          water, cloud_bottom, cloud_top, icmv)
      end do
    end do
    write(output_unit,'(a,3(1x,i0),*(1x,es14.7))') 'RATE', itime, memtime(1:2), large_scale, convective
  end do
  write(output_unit,'(a,1x,l1)') 'END', lprecint
  close(output_unit)
end program rrint1_timing_oracle
